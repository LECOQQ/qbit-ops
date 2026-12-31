"""The Space page: the folders as tabs, every torrent as large as its size,
full for what is on disk, and what deleting the one under the cursor would
free."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from functools import partial
from operator import is_

from qbit_core.features.hardlinks import HardlinkScan
from qbit_core.features.shared_files import DeleteFilesReport
from qbit_core.features.space import DiskFreeSpace, SpaceUsage
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, across, mix
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    tail_of,
    torrent_name,
    width_of,
)
from qbit_ops.tui.canvas.mosaic import Tile
from qbit_ops.tui.canvas.pages import space_links
from qbit_ops.tui.canvas.pages.space_data import (
    LEGEND,
    UNREAD,
    Addition,
    Block,
    Card,
    Folder,
    Kind,
    Library,
    Listed,
    Part,
    Plan,
    Tone,
    addition,
    addition_together,
    card,
    filled,
    first_block,
    folders_of,
    kind_of,
    library_of,
    library_together,
    lit_by,
    measured,
    neighbour,
    part_of,
    plan,
    shared_starts,
    space_together,
    telling_part,
    wrapped,
)
from qbit_ops.tui.canvas.pages.torrents_data import Mood
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.sizing import Sizing, by_instance
from qbit_ops.tui.canvas.stage import MOVING, STILL, Page, Stage, reason
from qbit_ops.tui.canvas.strokes import bar, dots
from qbit_ops.tui.canvas.windows.change import Target
from qbit_ops.tui.canvas.windows.light_up import Light, LightUpWindow
from qbit_ops.tui.canvas.windows.torrent_menu import torrent_menu
from qbit_ops.tui.state import ConnectionState, TuiState

#: Every dot of a cell, one in two, or one in four.
_FULL, _SPARSE, _THIN = 0xFF, 0x01 | 0x10 | 0x04 | 0x80, 0x02 | 0x20
#: The dots of a cell's right column and bottom row, left empty between
#: two blocks.
_RIGHT, _BOTTOM = 0x08 | 0x10 | 0x20 | 0x80, 0x40 | 0x80
#: Blocks of a folder that may carry their name, in the whole disk and alone.
_NAMED, _NAMED_ALONE = 8, 16
_GAUGE = 10
#: Above so many cells, a brighter cursor would dazzle.
_LARGE_BLOCK = 80
#: From this rate a moving block takes its colour whole.
_FULL_RATE = 9 * 1024**2
#: What needs someone, said with its sign on the block.
_SIGNED = (Kind.FAILING, Kind.LOST)
_NOT_HERE = "files not found here"
_SOME_NOT_HERE = "some not found here"
#: Seconds the files wait for the free space of the folders, then are read
#: without the folders still not told.
_FREE_SPACE_WAIT = 5.0

_FolderKey = tuple[str | None, str]


def _free(state: TuiState) -> Sequence[DiskFreeSpace] | None:
    """A reading that failed since says nothing of now: none is known."""
    read = state.free_space
    return () if read.failure is not None else read.value


class SpacePage(Page):
    title = "Space"
    keys = (
        ("Move", "↑ ↓ ← →"),
        ("Next Folder", "tab"),
        ("Previous Folder", "shift tab"),
        ("Open Folder, Torrent", "enter"),
        ("Whole Disk", "esc"),
        None,
        ("Filters", "f"),
        ("Select", "space"),
        ("Select Lit", "ctrl a"),
        ("Actions", "a"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        #: The folder looked at, `None` for the whole disk.
        self._view: _FolderKey | None = None
        #: The torrent the cursor stays on.
        self._at: str | None = None
        self._size = (0, 0)
        self._usage: SpaceUsage | None = None
        #: Whose space it is, and the readings it comes from.
        self._of: tuple[str, ...] = ()
        self._from: tuple[SpaceUsage | None, ...] = ()
        #: One of several instances has no reading yet.
        self._missing = False
        self._folders: list[Folder] = []
        self._plan = Plan((), ())
        self._laid: tuple[object, ...] = ()
        self._here: Block | None = None
        self._library: Library | None = None
        self._read: tuple[object, ...] = ()
        self._kinds: list[Kind] = []
        #: Up and down, of each block that is one torrent.
        self._rates: list[tuple[int, int]] = []
        self._legend: list[tuple[Kind, str]] = []
        #: A block of the map does not say what it holds on disk.
        self._unread = False
        self._marked: tuple[object, ...] = ()
        self._target: tuple[str, ...] = ()
        self._aimed: tuple[object, ...] = ()
        #: With several instances on screen: the target by instance, what
        #: each answered of it, and whether one is still to answer.
        self._parts: dict[str, tuple[str, ...]] = {}
        self._parted: tuple[str, ...] = ()
        self._sizing = Sizing(self)
        self._owed = False
        #: The links are read once each time the page shows, or when asked.
        self._links_owed = True
        #: Since when the read waits for free space alone.
        self._waits_since: float | None = None
        #: The rereads asked: the answer of an earlier one is dropped.
        self._links_asked = 0
        self._links_failed = False
        #: The instances the links were read of.
        self._links_of: tuple[str, ...] = ()
        #: Those with a folder not found here, while another is.
        self._links_partly: frozenset[str] = frozenset()
        #: What was read, and the refreshes the moved torrents come from.
        self._links_read: HardlinkScan | None = None
        self._moved_of: tuple[object, ...] = ()
        #: What deleting the target frees, links counted, and what for.
        self._unlinked_for: tuple[object, ...] = ()
        self._unlinked: tuple[DeleteFilesReport | None, bool] = (None, False)
        stage.read_links = self._read_links_again
        stage.forget_links = self._forget_links
        stage.keep_links = self._keep_links
        #: The switches "Not Hardlinked" and "Quiet for 90 Days".
        self._alone = self._quiet = False
        #: What they light, `None` when neither is on, and what that rests on.
        self._lit: frozenset[str] | None = None
        self._lit_for: tuple[object, ...] = ()
        #: What is lit of each block, of the map, and of each tab.
        self._lit_blocks: list[Part] = []
        self._lit_map = Part(0, 0, 0)
        self._lit_tabs: list[Part] = []
        #: What each switch alone would light, and what that rests on.
        self._alone_part = self._quiet_part = Part(0, 0, 0)
        self._parts_for: tuple[object, ...] = ()

    # -- what is on the map ----------------------------------------------------

    def advance(self, dt: float) -> None:
        # A selection does not wait, unseen, for a silent instance.
        heard = {member.name for member in together.members(self.stage)}
        for member in together.every(self.stage):
            if member.name not in heard:
                member.controller.clear_selection()
        self._owed = False
        if self.shown and self._links_owed:
            self._read_links()
        if self.shown:
            self._follow_moves()
        if self.shown and together.shown(self.stage):
            self._owed = self._sizing.ask(self._targets())

    def gone(self) -> None:
        self._links_owed = True
        self._waits_since = None

    # -- the links of the files ------------------------------------------------

    def _read_links(self) -> None:
        """Of every instance on screen, once each has listed its torrents or
        will not soon."""
        members = together.every(self.stage)
        listed = [each for each in members if each.state.status is not None]
        connecting = any(
            each.state.status is None
            and each.state.connection is ConnectionState.CONNECTING
            for each in members
        )
        # The folders whose free space is known are read with the files.
        sizing = any(
            each.state.connection is ConnectionState.CONNECTED
            and each.controller.may_read_data()
            and each.state.free_space.value is None
            and each.state.free_space.failure is None
            for each in listed
        )
        if not listed or connecting:
            return
        if sizing:
            if self._waits_since is None:
                self._waits_since = self.stage.now
            if self.stage.now - self._waits_since < _FREE_SPACE_WAIT:
                return
        sources = [
            space_links.Source(
                each.name,
                each.controller.name,
                each.controller.listed_torrents,
                each.state.free_space.value or (),
            )
            for each in members
        ]
        of = tuple(source.member for source in sources if source.torrents)
        if self.stage.scan(
            partial(space_links.read, sources),
            partial(self._take_links, self._links_asked, of),
        ):
            self._links_owed = False
            self._links_failed = False

    def _take_links(
        self,
        asked: int,
        of: tuple[str, ...],
        answer: space_links.Found | None,
        error: Exception | None,
    ) -> None:
        if asked != self._links_asked:
            return
        if answer is None:
            self._links_failed = True
            if self.shown and error is not None:
                self.stage.warn(f"Files not read: {reason(error)}")
            return
        scan, refused, self._links_partly = answer
        self.stage.links, self._links_of = scan, of
        self._links_read, self._moved_of = scan, ()
        # A switch which can no longer be turned is not left on.
        if of and len(self._not_found()) == len(of):
            self._alone = False
        if not self.shown:
            return
        if refused is not None:
            self.stage.warn(reason(refused))
        elif not scan.complete:
            self.stage.warn("Not every file was read in time")

    def _forget_links(self) -> None:
        self.stage.links = self._links_read = None
        self._links_asked += 1
        self._links_owed = False

    def _keep_links(self, scan: HardlinkScan) -> None:
        self.stage.links = self._links_read = scan
        self._moved_of = ()

    def _read_links_again(self) -> None:
        self._forget_links()
        self._links_owed = True
        self._waits_since = None
        # Read once already, they are read again wherever the user is.
        if self.shown or self._links_of:
            self._read_links()

    def _follow_moves(self) -> None:
        """A torrent moved since the read is not taken for read: looked for
        again only when an instance has listed its torrents again."""
        if self._links_read is None:
            return
        members = together.every(self.stage)
        of = tuple(member.state.status for member in members)
        if len(of) == len(self._moved_of) and all(map(is_, of, self._moved_of)):
            return
        self._moved_of = of
        followed = self._links_read.since_moved(
            {
                member.name: member.controller.listed_torrents
                for member in members
            }
        )
        # The same as before keeps what was worked out of it.
        if followed != self.stage.links:
            self.stage.links = followed

    def _freed_past_links(
        self,
        report: DeleteFilesReport | None,
        target: tuple[str, ...],
        kept: set[tuple[str, str]],
    ) -> tuple[DeleteFilesReport | None, bool]:
        """`space_links.without_links`, worked out again only when what it
        rests on has changed: every file of the target is walked."""
        asked = (report, target, self.stage.links)
        if asked != self._unlinked_for:
            self._unlinked_for = asked
            self._unlinked = space_links.without_links(
                report, target, kept, self.stage.links
            )
        return self._unlinked

    # -- the switches ----------------------------------------------------------

    @property
    def switched(self) -> tuple[bool, bool]:
        return self._alone, self._quiet

    def switch(self, alone: bool, quiet: bool) -> None:
        """Turn the switches, and bring the cursor to something lit."""
        self._alone, self._quiet = alone, quiet
        self._light()
        here, lit = self._here, self._lit
        if lit is None or here is None:
            return
        if not here.rest and here.hashes & lit:
            return
        found = [b for b in self._plan.blocks if not b.rest and b.hashes & lit]
        if found:
            self._put_cursor(max(found, key=lambda b: b.size or 0))

    def lights(self) -> list[Light]:
        """The rows of the window of the switches."""
        library, links = self._library, self.stage.links
        if library is None:
            return []
        asked = (self._read, links)
        if asked != self._parts_for:
            self._parts_for = asked
            now = datetime.now().astimezone()
            listed = library.listed.values()
            self._alone_part, self._quiet_part = (
                part_of(
                    listed,
                    lit_by(library, links, now, alone=alone, quiet=not alone),
                )
                for alone in (True, False)
            )
        alone, quiet = self.switched
        first = Light(
            "Not Hardlinked",
            measured(self._alone_part.size, self._alone_part.unknown),
            alone,
            partial(self.switch, not alone, quiet),
        )
        missing = self._not_found()
        if links is None:
            why = "files not read" if self._links_failed else "reading files…"
            first = Light("Not Hardlinked", why, None)
        elif missing and len(missing) == len(self._links_of):
            opener = self._finder(missing[0])
            first = Light("Not Hardlinked", _NOT_HERE, None, opener)
        # With several instances, each one not found has its own way in.
        others = [
            Light(name, _NOT_HERE, None, self._finder(name), switch=False)
            for name in missing
            if together.shown(self.stage)
        ]
        if links is not None:
            others += [
                Light(
                    name or "Files",
                    _SOME_NOT_HERE,
                    None,
                    self._finder(name),
                    switch=False,
                )
                for name in self._links_of
                if name in self._links_partly
            ]
        return [
            first,
            *others,
            Light(
                "Quiet for 90 Days",
                measured(self._quiet_part.size, self._quiet_part.unknown),
                quiet,
                partial(self.switch, alone, not quiet),
            ),
        ]

    def _open_lights(self) -> None:
        self.stage.show(LightUpWindow(self.stage, self))

    def _not_found(self) -> list[str]:
        """The instances of which no file is where its path says."""
        links = self.stage.links
        if links is None or not links.complete:
            return []
        return [name for name in self._links_of if not links.found(name)]

    def _finder(self, instance: str) -> Callable[[], None]:
        def find() -> None:
            from qbit_ops.tui.canvas.windows.find_files import FindFilesWindow

            self.stage.close()
            self.stage.show(FindFilesWindow(self.stage, instance))

        return find

    def _light(self) -> None:
        """What the switches which are on light, and what it weighs."""
        library, alone, quiet = self._library, self._alone, self._quiet
        asked = (self._laid, self._read, self.stage.links, alone, quiet)
        if asked == self._lit_for:
            return
        self._lit_for = asked
        if library is None or not (alone or quiet):
            self._lit = None
            return
        now = datetime.now().astimezone()
        lit = lit_by(library, self.stage.links, now, alone=alone, quiet=quiet)
        self._lit = lit
        blocks = self._plan.blocks
        self._lit_blocks = [part_of(block.torrents, lit) for block in blocks]
        self._lit_map = part_of(
            (torrent for block in blocks for torrent in block.torrents), lit
        )
        folders = [folder.torrents for folder in self._folders]
        every = (torrent for torrents in folders for torrent in torrents)
        self._lit_tabs = [
            part_of(torrents, lit) for torrents in (every, *folders)
        ]

    def _select_lit(self) -> None:
        """Select the lit torrents of the map, and nothing else."""
        assert self._lit is not None
        lit = frozenset().union(*(b.hashes for b in self._plan.blocks))
        lit &= self._lit
        offered = self._offered()
        self._clear_selection()
        for name in lit & offered:
            self._toggle(name)
        hidden = len(lit - offered)
        if hidden:
            said = plural(hidden, "torrent")
            self.stage.warn(f"{said} hidden in Torrents, not selected")

    def pace(self) -> float:
        return MOVING if self._owed else STILL

    def _targets(self) -> dict[str, tuple[str, ...]]:
        """The torrents targeted on each instance, by their own hashes."""
        target = self._aimed_at()
        if target is not self._parted:
            self._parted = target
            self._parts = by_instance(target)
        return self._parts

    def _number(self) -> int:
        """The place of the folder looked at among the tabs."""
        for number, folder in enumerate(self._folders, 1):
            if (folder.path, folder.name) == self._view:
                return number
        self._view = None
        return 0

    def _read_usage(self) -> None:
        """The space of the instances on screen, made one when several are."""
        members = together.members(self.stage)
        names = tuple(member.name for member in members)
        read = tuple(member.state.space.value for member in members)
        if names == self._of and all(map(is_, read, self._from)):
            return
        self._of, self._from = names, read
        held = [
            (name, usage)
            for name, usage in zip(names, read, strict=True)
            if usage is not None
        ]
        self._missing = len(held) < len(names)
        if not held:
            self._usage, self._folders = None, []
        elif names == ("",):
            self._usage = held[0][1]
            self._folders = folders_of(self._usage)
        else:
            self._usage, self._folders = space_together(held)

    def _lay(self) -> None:
        """Bring the map and the cursor to what the state holds."""
        self._read_usage()
        usage = self._usage
        width, height = self._size
        number = self._number()
        laid = (id(usage), width, height, self._view)
        if laid != self._laid:
            self._laid = laid
            rows = narrow.space_rows(height)
            area = Tile(2, rows.map, max(0, width - 4), max(0, rows.map_height))
            self._plan = (
                plan(self._folders, number, area)
                if self._folders
                else Plan((), ())
            )
            # Laid out again, the cursor stays on its torrent, moved or not;
            # in another view, on the one it was last moved to.
            keep, here = self._at, self._here
            if here is not None and keep not in here.hashes:
                keep = here.torrents[0].hash
            self._here = next(
                (b for b in self._plan.blocks if keep in b.hashes), None
            ) or first_block(self._plan.blocks)
        self._read_library()
        self._light()

    def _read_library(self) -> None:
        usage = self._usage
        sources = [
            (
                member.name,
                member.controller.library,
                member.state.trackers.value,
            )
            for member in together.members(self.stage)
        ]
        read = (id(usage), *(id(part) for _, *two in sources for part in two))
        if usage is None:
            self._library, self._read = None, ()
        elif read != self._read:
            self._read = read
            listed = [
                Listed(
                    name,
                    torrents,
                    frozenset() if reading is None else reading.silent,
                    frozenset() if reading is None else reading.unregistered,
                )
                for name, torrents, reading in sources
            ]
            if self._of == ("",):
                self._library = library_of(usage, *listed[0][1:])
            else:
                self._library = library_together(usage, listed)

    def _mark(self) -> None:
        """What each block shows, and what each sign of the legend sums."""
        library = self._library
        marked = (self._laid, self._read)
        if library is None or marked == self._marked:
            return
        self._marked = marked
        self._kinds, self._rates = [], []
        sums: dict[Kind, int] = {}
        short: set[Kind] = set()
        for block in self._plan.blocks:
            kinds, unsized = [], []
            for torrent in block.torrents:
                snapshot = library.torrents.get(torrent.hash)
                if snapshot is None:
                    continue
                kind = kind_of(
                    snapshot,
                    library.silent,
                    library.unregistered,
                    torrent.hash,
                )
                kinds.append(kind)
                if torrent.size is None:
                    short.add(kind)
                    unsized.append(kind)
                sums[kind] = sums.get(kind, 0) + (torrent.size or 0)
            # The small ones stay quiet together; those of unknown size are
            # drawn nowhere else, so their block says their state.
            shown = unsized if block.rest else kinds
            self._kinds.append(min(shown, default=Kind.QUIET))
            alone = None
            if not block.rest:
                alone = library.torrents.get(block.torrents[0].hash)
            self._rates.append(
                (0, 0)
                if alone is None
                else (alone.upload_rate, alone.download_rate)
            )
        self._legend = [
            (
                kind,
                measured(
                    sums[kind] if sums[kind] or kind not in short else None,
                    kind in short,
                ),
            )
            for kind in Kind
            if kind in sums
        ]
        self._unread = any(block.unread for block in self._plan.blocks)

    def _selected(self) -> set[str]:
        """The selection of every instance on screen, as the map names it."""
        return {
            together.key(member.name, torrent_hash)
            for member in together.members(self.stage)
            for torrent_hash in member.state.selected_hashes
        }

    def _offered(self) -> set[str]:
        """What Torrents shows of every instance on screen."""
        return {
            together.key(member.name, torrent_hash)
            for member in together.members(self.stage)
            for torrent_hash in member.controller.visible_hashes()
        }

    def wants_freed(self) -> tuple[str, ...]:
        # With several instances on screen, the page asks each itself.
        return () if together.shown(self.stage) else self._aimed_at()

    def _aimed_at(self) -> tuple[str, ...]:
        """The selection, else the torrents under the cursor."""
        if self._library is None:
            return ()
        here = self._here
        selected = self._selected()
        aimed = (self._read, here and here.hashes, frozenset(selected))
        if aimed != self._aimed:
            self._aimed = aimed
            listed = self._library.listed
            chosen = [h for h in selected if h in listed]
            if not chosen and here is not None:
                chosen = list(here.hashes)
            self._target = tuple(sorted(chosen))
        return self._target

    # -- the image -------------------------------------------------------------

    def draw(self, frame: Frame) -> list[Zone]:
        self._size = (frame.width, frame.height)
        self._lay()
        rows = narrow.space_rows(frame.height)
        if self._usage is None:
            failure = self._failure()
            row = rows.map + 2
            if failure is None:
                frame.write(3, row, "Reading the library", self._faint())
            else:
                x = frame.write(3, row, "!", frame.palette.warning)
                why = clipped(spelled(failure), frame.width - x - 3)
                frame.write(x + 1, row, why)
            return []
        if not self._folders:
            empty = "Reading the library" if self._missing else "No torrent yet"
            frame.write(3, rows.map + 2, empty, frame.palette.soft)
            return []
        self._mark()
        zones = self._draw_tabs(frame)
        zones += self._draw_map(frame)
        self._draw_legend(frame)
        for column in range(frame.width):
            frame.put(column, rows.rule, "─", frame.palette.rule)
        self._draw_frame(frame)
        return zones

    def _faint(self) -> Colour:
        return self.stage.palette.faint

    def _failure(self) -> str | None:
        """Why the space of the first instance which failed is not read."""
        for member in together.members(self.stage):
            said = member.state.space.failure
            if said is not None:
                return f"{member.name}: {said}" if member.name else said
        return None

    def _draw_tabs(self, frame: Frame) -> list[Zone]:
        palette, usage = frame.palette, self._usage
        assert usage is not None
        for column in range(frame.width):
            frame.put(column, 4, "─", palette.rule)
        labels = ["Whole Disk", *(folder.label for folder in self._folders)]
        if self._lit is None:
            unknown = sum(folder.unknown for folder in self._folders)
            sizes = [measured(usage.size, unknown)]
            sizes += [measured(f.size, f.unknown) for f in self._folders]
        else:
            sizes = [measured(p.size, p.unknown) for p in self._lit_tabs]
        tabs = list(zip(labels, sizes, strict=True))
        widths = [max(width_of(name), width_of(size)) for name, size in tabs]
        current = self._number()
        inside = self._here_folder()
        # "f Filters" and the number of switches on keep the right end.
        lights = self._alone + self._quiet
        filters = frame.width - 11 - 2 * bool(lights)
        limit = filters - 2
        # Scrolled as little as shows the current tab.
        start, used = current, widths[current]
        gap = narrow.tab_gap(frame.width)
        while start and used + widths[start - 1] + gap <= limit - 2:
            start -= 1
            used += widths[start] + gap
        zones: list[Zone] = []
        x = 2
        if start:
            frame.write(0, 2, "‹", palette.faint)
        frame.write(filters, 2, "f", bold=True)
        ink = palette.text if lights else palette.faint
        frame.write(filters + 2, 2, "Filters", ink)
        if lights:
            frame.write(frame.width - 3, 2, str(lights), palette.warning)
        zones.append(
            Zone(filters, 2, frame.width - 2, 3, self._open_lights),
        )
        for number in range(start, len(tabs)):
            name, size = tabs[number]
            width = min(widths[number], limit - 2)
            if x + width > limit:
                frame.write(limit, 2, "›", palette.faint)
                break
            chosen, holds = number == current, number == inside
            ink = palette.text if chosen or holds else palette.soft
            frame.write(x, 2, name, ink, bold=True)
            said, _, unit = size.rpartition(" ")
            end = x
            if said:
                ink = palette.text if chosen else palette.soft
                end = frame.write(x, 3, said, ink) + 1
            frame.write(end, 3, unit, palette.faint)
            for column in range(width):
                if chosen:
                    part = column / width
                    frame.put(x + column, 4, "━", across(palette.brand, part))
                elif holds:
                    frame.put(x + column, 4, "━", palette.faint)
            zones.append(Zone(x - 1, 2, x + width + 1, 5, self._opener(number)))
            x += width + gap
        return zones

    def _opener(self, number: int) -> Callable[[], None]:
        def open_folder() -> None:
            folder = self._folders[number - 1] if number else None
            view = folder and (folder.path, folder.name)
            if view != self._view:
                self._view, self._here = view, None

        return open_folder

    def _here_folder(self) -> int | None:
        """In the whole disk, the number of the folder the cursor is in."""
        if self._here is None or not self._plan.titles:
            return None
        return self._plan.titles[self._here.zone].folder

    def _draw_map(self, frame: Frame) -> list[Zone]:
        palette, here = frame.palette, self._here
        zones: list[Zone] = []
        for number, title in enumerate(self._plan.titles):
            x, y, width, text, size, folder = title
            moi = here is not None and here.zone == number
            line = palette.faint if moi else palette.line
            for column in range(width):
                frame.put(x + column, y, "─", line)
            z = frame.write(x, y, f"{clipped(text, width)} ", bold=True)
            if z + width_of(size) + 1 < x + width:
                end = frame.write(z, y, f"{size} ", palette.soft)
                _, space, unit = size.rpartition(" ")
                if space:
                    at = end - width_of(unit) - 1
                    frame.write(at, y, unit, palette.faint)
            if folder is not None:
                opener = self._opener(folder)
                zones.append(Zone(x, y, x + width, y + 1, opener))

        selected = self._selected()
        named = self._named()
        shared = shared_starts(list(named.values()))
        said_here = False
        offered = self._offered() if selected else set()
        for number, block in enumerate(self._plan.blocks):
            moi = block is here
            # A torrent Torrents hides is never selected: the others count.
            held = block.hashes & offered
            chosen = bool(held) and held <= selected
            look = self._kinds[number], self._rates[number]
            part = None if self._lit is None else self._lit_blocks[number]
            self._draw_block(frame, block, *look, moi, chosen, part)
            name = named.get(number)
            if part is not None and not part.count:
                name = None
            if block.rest or name is not None or moi:
                said = self._draw_name(
                    frame, block, shared.get(name or "", ""), moi, part
                )
                said_here = said_here or (moi and said)
            x, y, width, height = block.tile
            marks = "✓" if chosen else ""
            if self._kinds[number] in _SIGNED and (part is None or part.count):
                marks += LEGEND[self._kinds[number]][0]
            # A name leaves the first row free.
            if block.unread:
                far = max(len(marks), width - 2)
                frame.write(x + far, y, UNREAD[0][: width - far], bold=True)
            frame.write(x, y, marks[:width], bold=True)
            zones.append(
                Zone(x, y, x + width, y + height, self._pointer(block))
            )
        if here is not None and not said_here:
            self._draw_label(frame, here)
        return zones

    def _pointer(self, block: Block) -> Callable[[], None]:
        def point() -> None:
            self._put_cursor(block)

        return point

    def _named(self) -> dict[int, str]:
        """The largest blocks of each folder, by their place, and the name of
        each."""
        most = _NAMED if self._plan.titles else _NAMED_ALONE
        found: dict[int, str] = {}
        counts: dict[int, int] = {}
        ranked = sorted(
            (
                (-block.tile.width * block.tile.height, number)
                for number, block in enumerate(self._plan.blocks)
                if not block.rest
            )
        )
        for _, number in ranked:
            block = self._plan.blocks[number]
            if counts.get(block.zone, 0) < most:
                counts[block.zone] = counts.get(block.zone, 0) + 1
                found[number] = torrent_name(block.torrents[0].name)
        return found

    def _draw_block(
        self,
        frame: Frame,
        block: Block,
        kind: Kind,
        rates: tuple[int, int],
        moi: bool,
        chosen: bool,
        part: Part | None,
    ) -> None:
        """`part` is what the switches light of the block, `None` when none
        is on."""
        palette = frame.palette
        x, y, width, height = block.tile
        colour = {
            Kind.FAILING: palette.error,
            Kind.LOST: palette.warning,
            Kind.SENDING: palette.upload[1],
            Kind.RECEIVING: palette.download[1],
            Kind.QUIET: mix(palette.background, palette.faint, 0.62),
            Kind.STOPPED: mix(palette.background, palette.faint, 0.4),
        }[kind]
        if block.rest and kind is Kind.QUIET:
            colour = mix(palette.background, palette.faint, 0.4)
        elif not block.rest and kind in (Kind.SENDING, Kind.RECEIVING):
            # Brighter the faster it goes, as on the Torrents page.
            rate = rates[kind is Kind.RECEIVING]
            idle = mix(palette.background, palette.faint, 0.7)
            colour = mix(idle, colour, 0.5 + 0.5 * strength(rate, _FULL_RATE))
        if moi or chosen:
            small = width * height <= _LARGE_BLOCK
            toward = 0.85 if moi and small else 0.55
            colour = mix(colour, palette.text, toward)
        full = _SPARSE if block.rest or kind is Kind.STOPPED else _FULL
        if part is not None:
            full = _FULL if part.count else _SPARSE
            if not part.count:
                unlit = 0.7 if moi else 0.28
                colour = mix(palette.background, palette.faint, unlit)
            elif block.rest or kind in (Kind.QUIET, Kind.STOPPED):
                lift = 0.95 if moi or chosen else 0.62
                colour = mix(palette.background, palette.text, lift)
        done, full, dimmed = _extent(palette, block, width, part, full, colour)
        hollow = _SPARSE if full == _FULL else _THIN
        rounded = width >= 3 and height >= 2
        for line in range(height):
            for column in range(width):
                bits, ink = full, colour
                if column >= done:
                    bits, ink = hollow, dimmed
                edge = column in (0, width - 1)
                if column == width - 1:
                    bits &= ~_RIGHT
                if line == height - 1:
                    bits &= ~_BOTTOM
                if rounded and edge and line == 0:
                    bits &= ~0x01
                if rounded and edge and line == height - 1:
                    bits &= ~0x04
                frame.put(x + column, y + line, dots(bits), ink)

    def _draw_name(
        self,
        frame: Frame,
        block: Block,
        shared: str,
        moi: bool,
        part: Part | None,
    ) -> bool:
        """Write what a block is inside it. `False` when it does not fit."""
        x, y, width, height = block.tile
        if width < 3 or height < 1:
            return False
        weight = block.size, block.unknown
        if block.rest:
            count = counted(len(block.torrents))
            name = f"{count} smaller"
            if part is not None:
                name = f"{counted(part.count)} of {count} smaller"
                weight = part.size, part.unknown
            elif block.size is None:
                name = f"{count} of unknown size"
        else:
            name = torrent_name(block.torrents[0].name)
        place = min(4, height - 2)
        short = telling_part(name, shared)
        lines, margin = ["…"], 0
        if width >= 9 and height >= 3:
            # Whole, else without its margins, else what sets it apart.
            for said, margin in ((name, 1), (name, 0), (short, 1), (short, 0)):
                lines = wrapped(said, width - 2 - 2 * margin, place)
                if not lines[-1].endswith("…"):
                    break
        cut = lines[-1].endswith("…")
        roomy = short == name and lines != ["…"] and width >= 10
        if cut and not (roomy and height >= 5):
            return False
        palette = frame.palette
        shown = [(line, palette.text) for line in lines]
        size = measured(*weight)
        if len(lines) < place and width_of(size) <= width - 2 - 2 * margin:
            shown.append((size, palette.soft))
        top = y + (height - len(shown)) // 2
        longest = max(width_of(line) for line, _ in shown)
        pad = " " * margin
        for row, (line, ink) in enumerate(shown):
            gap = " " * (longest - width_of(line))
            text = f"{pad}{line}{gap}{pad}"
            bold = moi and ink == palette.text
            frame.write(x + 1, top + row, text, ink, bold=bold)
        return True

    def _draw_label(self, frame: Frame, block: Block) -> None:
        """The name follows the cursor: beside a block it does not fit in."""
        x, y, _, height = block.tile
        if block.rest:
            name = plural(len(block.torrents), "smaller torrent")
        else:
            name = clipped(torrent_name(block.torrents[0].name), 40)
        size = measured(block.size, block.unknown)
        length = width_of(name) + width_of(size) + 4
        x = max(2, min(x - 1, frame.width - 2 - length))
        top = narrow.space_rows(frame.height).map
        y = y - 1 if y - 1 > top else y + height
        end = frame.write(x, y, f" {name} ", bold=True)
        frame.write(end, y, f" {size} ", frame.palette.soft)

    def _draw_lit_legend(self, frame: Frame, row: int) -> None:
        """What is lit, how many and how much, and what the rest is."""
        palette = frame.palette
        switches = (
            ("not hardlinked", self._alone),
            ("quiet for 90 days", self._quiet),
        )
        said = " and ".join(name for name, on in switches if on)
        sign = mix(palette.background, palette.text, 0.62)
        x = frame.write(2, row, "●", sign) + 1
        x = frame.write(x, row, said[:1].upper() + said[1:], palette.soft) + 2
        count, size, unknown = self._lit_map
        total = f"{plural(count, 'torrent')}, {measured(size, unknown)}"
        x = frame.write(x, row, total, bold=True) + 3
        if x + width_of("· The rest") < frame.width:
            x = frame.write(x, row, "·", palette.faint) + 1
            x = frame.write(x, row, "The rest", palette.faint) + 3
        if self._unread and x + len(UNREAD[1]) + 2 < frame.width:
            x = frame.write(x, row, UNREAD[0], palette.text, bold=True) + 1
            frame.write(x, row, UNREAD[1], palette.faint)

    def _draw_legend(self, frame: Frame) -> None:
        palette, row = frame.palette, narrow.space_rows(frame.height).legend
        if self._lit is not None:
            self._draw_lit_legend(frame, row)
            return
        inks = {
            Kind.FAILING: palette.error,
            Kind.LOST: palette.warning,
            Kind.SENDING: palette.upload[1],
            Kind.RECEIVING: palette.download[1],
            Kind.QUIET: mix(palette.background, palette.faint, 0.8),
            Kind.STOPPED: palette.faint,
        }
        minor = (Kind.QUIET, Kind.STOPPED)

        unread = len(UNREAD[1]) + 5 if self._unread else 0

        def length(sized: tuple[Kind, ...]) -> int:
            return unread + sum(
                len(LEGEND[kind][1])
                + 5
                + (width_of(size) + 1 if kind in sized else 0)
                for kind, size in self._legend
            )

        sized: tuple[Kind, ...] = ()
        major = tuple(kind for kind in Kind if kind not in minor)
        for tried in (tuple(Kind), major):
            if length(tried) <= frame.width - 1:
                sized = tried
                break
        x = 2
        for kind, size in self._legend:
            sign, name = LEGEND[kind]
            x = frame.write(x, row, sign, inks[kind], bold=True) + 1
            x = frame.write(x, row, name, palette.faint)
            if kind in sized:
                x = frame.write(x + 1, row, size, palette.soft)
            x += 3 if sized else 2
        if self._unread:
            x = frame.write(x, row, UNREAD[0], palette.text, bold=True) + 1
            frame.write(x, row, UNREAD[1], palette.faint)

    def _cards(self) -> tuple[Card, Addition] | None:
        library, here = self._library, self._here
        target = self._aimed_at()
        if library is None or here is None or not target:
            return None
        state = self.stage.state
        grouped = together.shown(self.stage)
        report, failed = None, False
        if grouped:
            report, failed = self._sizing.report(self._targets())
        else:
            freed = state.freed.current
            if freed is not None and freed[0] == target:
                report = freed[1]
            failed = (
                state.freed.failure is not None and state.freed_failed == target
            )
        number = self._number()
        if number:
            folder = self._folders[number - 1].label
        else:
            folder = self._plan.titles[here.zone].text
        selected = any(h in library.listed for h in self._selected())
        what = card(
            target,
            library,
            selected=selected,
            folder=folder,
            report=report,
            now=datetime.now().astimezone(),
            links=self.stage.links,
        )
        if grouped:
            kept = self._sizing.kept(self._targets())
        else:
            shared = () if report is None else report.shared
            kept = {("", one.hash.lower()) for one in shared}
        report, hardlinked = self._freed_past_links(report, target, kept)
        if grouped:
            # The disk of one which does not answer says nothing of now.
            free = {
                member.name: _free(member.state) if member.answering else ()
                for member in together.members(self.stage)
            }
            disk = addition_together(
                target,
                library,
                free,
                report,
                failed=failed,
                hardlinked=hardlinked,
                links=self.stage.links,
            )
        else:
            disk = addition(
                target,
                library,
                _free(state),
                report,
                failed=failed,
                hardlinked=hardlinked,
                links=self.stage.links,
            )
        return what, disk

    def _draw_frame(self, frame: Frame) -> None:
        """Below, on the left what it is, on the right the sum: what is free,
        what deleting frees, what would then be free."""
        found = self._cards()
        if found is None:
            return
        what, disk = found
        palette, y = frame.palette, narrow.space_rows(frame.height).foot
        if narrow.short(frame.height):
            _draw_short_foot(frame, what, disk, y)
            return
        right = frame.width - 2 - narrow.side_width(frame.width)
        large = right - 6
        inks = {
            Tone.PLAIN: palette.text,
            Tone.SOFT: palette.soft,
            Tone.FAINT: palette.faint,
            Tone.WARNING: palette.warning,
            Tone.GOOD: palette.ok,
        }
        name = clipped(what.name, large - 11)
        x = frame.write(2, y, name, bold=True)
        if what.selected and not name.endswith("selected"):
            frame.write(x + 2, y, "selected", palette.faint)
        x = 2
        if what.mood in (Mood.WARNING, Mood.ERROR):
            ink = palette.error if what.mood is Mood.ERROR else palette.warning
            x = frame.write(x, y + 1, what.mood.value, ink, bold=True) + 1
        phrase = _fitted(what.phrase, large - 2)
        ink = palette.text if x > 2 else palette.soft
        frame.write(x, y + 1, clipped(phrase, large - x + 2), ink)
        x = 2
        for fact in what.facts:
            gauge = 0 if fact.gauge is None else _GAUGE + 2
            place = max(len(fact.title), width_of(fact.value) + gauge)
            if x + place > 2 + large:
                break
            frame.write(x, y + 3, fact.title, palette.faint)
            said, _, unit = fact.value.rpartition(" ")
            if fact.title == "Added" and said:
                said, _, unit = fact.value.partition(" ")
            end = x
            if said:
                strong = fact.title == "Size"
                ink = inks[fact.tone]
                end = frame.write(x, y + 4, said, ink, bold=strong) + 1
                end = frame.write(end, y + 4, unit, palette.faint)
            else:
                strong = fact.title == "Ratio"
                end = frame.write(x, y + 4, unit, inks[fact.tone], bold=strong)
            if fact.gauge is not None:
                bar(
                    frame,
                    end + 2,
                    y + 4,
                    _GAUGE,
                    fact.gauge,
                    palette.upload,
                )
            x += place + 4
        self._draw_sum(frame, disk, right, y)

    def _draw_sum(self, frame: Frame, disk: Addition, x: int, y: int) -> None:
        palette, end = frame.palette, frame.width - 2
        where = tail_of(disk.where, end - x)
        frame.write(x, y, where, palette.faint)

        def measure(row: int, value: str, ink: Colour, *, bold=False) -> None:
            said, _, unit = value.rpartition(" ")
            if not said or not unit.endswith("B"):
                frame.write_right(end, row, value, ink)
                return
            start = end - width_of(unit)
            frame.write(start, row, unit, palette.faint)
            frame.write_right(start - 1, row, said, ink, bold=bold)

        frame.write(x, y + 2, "Free now", palette.faint)
        measure(y + 2, disk.now, palette.soft)
        frame.write(x, y + 3, "Deleting frees", palette.faint)
        ink = {Tone.GOOD: palette.ok, Tone.WARNING: palette.warning}.get(
            disk.frees_tone, palette.faint
        )
        measure(y + 3, disk.frees, ink)
        known = disk.after.endswith("B")
        ink = palette.text if known else palette.faint
        frame.write(x, y + 4, "Free after", ink, bold=known)
        measure(y + 4, disk.after, ink, bold=known)

    # -- keys ------------------------------------------------------------------

    def reset(self) -> None:
        self._alone = self._quiet = False
        self._clear_selection()
        self._view = self._at = self._here = None
        # Laid out again, even when the view does not change.
        self._laid = ()
        self._lay()

    def _clear_selection(self) -> None:
        for member in together.members(self.stage):
            member.controller.clear_selection()

    def hints(self) -> Sequence[Hint | None]:
        here = self._here
        if here is None:
            return (Hint("+", "Add"), None, Hint("?", "Help"))
        opens = "Torrents"
        number = self._here_folder()
        if number is not None:
            label = self._folders[number - 1].label
            opens = f"Open {clipped(label, 12)}"
        filtering = self._lit is not None
        back = self._view is not None or bool(self._selected()) or filtering
        lit_key = (Hint("ctrl a", "Select Lit"),) if filtering else ()
        return (
            Hint("↑↓←→", "Move"),
            Hint(BOTH_TABS, "Folder"),
            Hint("enter", opens),
            *([Hint("esc", "Back")] if back else ()),
            None,
            Hint("space", "Select"),
            *lit_key,
            Hint("a", "Actions"),
            None,
            Hint("?", "Help"),
        )

    def press_key(self, key: str) -> bool:
        self._lay()
        here = self._here
        if key == "escape":
            if self._selected():
                self._clear_selection()
            elif any(self.switched):
                self.switch(False, False)
            else:
                self._opener(0)()
        elif here is None:
            return False
        elif key == "f":
            self._open_lights()
        elif key == "ctrl+a" and self._lit is not None:
            self._select_lit()
        elif key in ("up", "down", "left", "right"):
            self._put_cursor(neighbour(self._plan.blocks, here, key))
        elif key in ("tab", "shift+tab"):
            step = 1 if key == "tab" else -1
            number = (self._number() + step) % (len(self._folders) + 1)
            self._opener(number)()
        elif key in ("space", "a"):
            (self._select if key == "space" else self._open_actions)(here)
        elif key == "enter":
            number = self._here_folder()
            if number is not None:
                self._opener(number)()
            else:
                self.stage.go_to("Torrents", here.torrents[0].hash)
        else:
            return False
        self._lay()
        return True

    def _open_actions(self, block: Block) -> None:
        """The menu on the selection, else on the torrents of `block`."""
        keys = self._selected() or block.hashes
        found = [
            (member, one)
            for member in together.members(self.stage)
            for one in member.controller.library
            if together.key(member.name, one.hash) in keys
        ]
        if not found:
            return
        owners = ()
        if together.shown(self.stage):
            owners = tuple(member for member, _ in found)
        target = Target(
            tuple(one for _, one in found),
            forget=self._forget,
            owners=owners,
        )
        # A selection taken in another folder is not on this map.
        shown = frozenset().union(*(one.hashes for one in self._plan.blocks))
        tile = block.tile
        menu = torrent_menu(
            self.stage,
            replace(target, unshown=frozenset(target.keys) - shown),
            at=lambda: (tile.x + tile.width + 1, tile.y + 1),
        )
        self.stage.show(menu)

    def _forget(self, keys: Sequence[str]) -> None:
        """Drop these torrents from the selection of their instances."""
        gone = [together.split(key) for key in keys]
        for member in together.members(self.stage):
            hashes = [found for name, found in gone if name == member.name]
            member.controller.clear_selection_for(hashes)

    def _put_cursor(self, block: Block) -> None:
        self._here = block
        self._at = block.torrents[0].hash

    def _select(self, block: Block) -> None:
        """Toggle the torrents of a block. A selection never holds what the
        Torrents page hides: those are left out, and counted."""
        selected = self._selected()
        visible_now = self._offered()
        offered = block.hashes & visible_now
        if offered and offered <= selected:
            for one in offered:
                self._toggle(one)
            return
        for one in offered - selected:
            self._toggle(one)
        hidden = len(block.hashes - visible_now)
        if hidden:
            said = plural(hidden, "torrent")
            self.stage.warn(f"{said} hidden in Torrents, not selected")

    def _toggle(self, name: str) -> None:
        """Toggle a torrent in the selection of its instance."""
        instance, torrent_hash = together.split(name)
        owners = {
            member.name: member.controller
            for member in together.members(self.stage)
        }
        owners[instance].toggle_selection(torrent_hash)


def _extent(
    palette: Palette,
    block: Block,
    width: int,
    part: Part | None,
    full: int,
    colour: Colour,
) -> tuple[int, int, Colour]:
    """How far a block is drawn in `full` dots, those dots, and the ink beyond:
    what is not on disk yet is drawn with fewer dots, and dimmer."""
    done = filled(block, width)
    if done is None:
        full, done = _SPARSE, width
    dimmed = mix(palette.background, colour, 0.55)
    if part is None:
        return done, full, dimmed
    if not part.count:
        return width, full, dimmed
    if block.rest:
        # The small ones are lit as far as what they weigh, from the left.
        if part.size and block.size:
            done = -(-part.size * width // block.size)
        dimmed = mix(palette.background, palette.faint, 0.28)
    return done, full, dimmed


def _fitted(phrase: str, width: int) -> str:
    """The first sentence of `phrase` when the whole does not fit."""
    if width_of(phrase) <= width:
        return phrase
    return f"{phrase.split('. ')[0].rstrip('.')}."


def _draw_short_foot(frame: Frame, what: Card, disk: Addition, y: int) -> None:
    """Two lines: the name and the sum, then why and what it weighs."""
    palette, end = frame.palette, frame.width - 2
    named = _draw_short_sum(frame, disk, y)
    frame.write(2, y, clipped(what.brief, named - 4), bold=True)
    said = {fact.title: fact for fact in what.facts}
    size = said["Size"]
    facts = []
    # Told only when deleting would not free the whole of it.
    if size.value != disk.frees.removeprefix("+ "):
        facts.append(("size", size.value, palette.text))
    linked = said.get("Hardlinked")
    if linked is not None and linked.value not in ("no", "none"):
        ink = palette.warning
        if linked.tone is Tone.FAINT:
            ink = palette.faint
        facts.append(("hardlinked", linked.value, ink))
    ratio = said["Ratio"]
    faint = ratio.tone is Tone.FAINT
    facts.append(("ratio", ratio.value, palette.faint if faint else None))
    if "Seeds" in said:
        rare = said["Seeds"].tone is Tone.WARNING
        ink = palette.warning if rare else None
        facts.append(("seeds", said["Seeds"].value, ink))
    widths = (len(title) + width_of(value) + 4 for title, value, _ in facts)
    x = first = end - sum(widths) + 3
    for title, value, ink in facts:
        x = frame.write(x, y + 1, title, palette.faint) + 1
        for text, colour, bold in _measured(
            value, ink or palette.text, palette.faint
        ):
            x = frame.write(x, y + 1, text, colour, bold=bold)
        x += 3
    ink = {Mood.ERROR: palette.error, Mood.WARNING: palette.warning}.get(
        what.mood, palette.soft
    )
    room = first - 4
    frame.write(2, y + 1, clipped(_fitted(what.phrase, room), room), ink)


def _measured(
    value: str, ink: Colour, unit: Colour, *, bold: bool = False
) -> list[tuple[str, Colour, bool]]:
    """An amount with its unit stepping back, in the parts to write."""
    said, _, last = value.rpartition(" ")
    if not said or not last.endswith("B"):
        return [(value, ink, bold)]
    return [(said, ink, bold), (f" {last}", unit, False)]


def _draw_short_sum(frame: Frame, disk: Addition, y: int) -> int:
    """`Free now + what deleting frees = free after`, on the right. Returns
    the column where it starts."""
    palette = frame.palette
    faint = palette.faint
    # Nothing added: the sum says why in one word, "shared" or "kept". Not
    # of links, which the fact beside it already tells.
    said = disk.frees.removeprefix("+ ")
    said = "nothing" if said == "nothing, hardlinked" else said
    frees = said.removeprefix("nothing, ")
    gain = disk.frees.startswith("+ ")
    ink = {Tone.GOOD: palette.ok, Tone.WARNING: palette.warning}.get(
        disk.frees_tone, faint
    )
    known = disk.after.endswith("B")
    after = palette.text if known else faint
    parts = [
        ("Free ", faint, False),
        *_measured(disk.now, palette.soft, faint),
        (" + ", palette.ok if gain else faint, False),
        *_measured(frees, ink, faint),
        (" = ", faint, False),
        *_measured(disk.after, after, faint, bold=known),
    ]
    x = start = frame.width - 2 - sum(width_of(text) for text, _, _ in parts)
    for text, colour, bold in parts:
        x = frame.write(x, y, text, colour, bold=bold)
    return start

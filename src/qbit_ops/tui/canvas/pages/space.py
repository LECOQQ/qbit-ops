"""The Space page: the folders as tabs, every torrent as large as its size,
full for what is on disk, and what deleting the one under the cursor would
free."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from functools import partial
from operator import is_
from typing import Any, NamedTuple

from qbit_core.features.shared_files import DeleteFilesReport
from qbit_core.features.space import DiskFreeSpace, SpaceUsage
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, across, mix
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import Frame, clipped, tail_of, width_of
from qbit_ops.tui.canvas.mosaic import Tile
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
    measured,
    neighbour,
    plan,
    reports_together,
    shared_starts,
    space_together,
    telling_part,
    wrapped,
)
from qbit_ops.tui.canvas.pages.torrents_data import Mood
from qbit_ops.tui.canvas.stage import MOVING, STILL, Page, Stage
from qbit_ops.tui.canvas.strokes import bar, dots
from qbit_ops.tui.canvas.windows.change import Target
from qbit_ops.tui.canvas.windows.torrent_menu import torrent_menu
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import TuiController, TuiState

#: The first row of the map, and the rows the page keeps around it.
_TOP, _AROUND = 6, 18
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

_FolderKey = tuple[str | None, str]


class _Sized(NamedTuple):
    """What one instance answered of the torrents targeted on it."""

    hashes: tuple[str, ...]
    #: The space reading it was asked at.
    usage: SpaceUsage | None
    #: What of its listing the answer rests on.
    basis: object = None
    report: DeleteFilesReport | None = None
    failed: bool = False


def _size(
    controller: TuiController,
    hashes: tuple[str, ...],
    kept: _Sized | None,
    wanted: Callable[[], bool],
) -> tuple[object, DeleteFilesReport | None]:
    """Off the interface thread: both walk the whole listing. The file lists
    are read again only if what `kept` rests on has changed."""
    basis = controller.freed_basis(hashes)
    if kept is not None and basis == kept.basis:
        return basis, kept.report
    freed = controller.collect_freed(hashes, wanted)
    return basis, None if freed is None else freed[1]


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
        ("Select", "space"),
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
        self._sized: dict[str, _Sized] = {}
        self._owed = False

    # -- what is on the map ----------------------------------------------------

    def advance(self, dt: float) -> None:
        # A selection does not wait, unseen, for a silent instance.
        heard = {member.name for member in together.members(self.stage)}
        for member in together.every(self.stage):
            if member.name not in heard:
                member.controller.clear_selection()
        self._owed = False
        if self.shown and together.shown(self.stage):
            self._size_up()

    def pace(self) -> float:
        return MOVING if self._owed else STILL

    def _targets(self) -> dict[str, tuple[str, ...]]:
        """The torrents targeted on each instance, by their own hashes."""
        target = self._aimed_at()
        if target is not self._parted:
            self._parted = target
            found: dict[str, list[str]] = {}
            for one in target:
                instance, torrent_hash = together.split(one)
                found.setdefault(instance, []).append(torrent_hash)
            self._parts = {name: tuple(of) for name, of in found.items()}
        return self._parts

    def _size_up(self) -> None:
        """Ask each targeted instance what deleting its torrents would free,
        one at a time, and again once its space has been read since."""
        targets = self._targets()
        for member in together.members(self.stage):
            name, usage = member.name, member.state.space.value
            hashes = targets.get(name)
            controller = member.controller
            if hashes is None or not member.answering:
                continue
            known = self._sized.get(name)
            if known is not None and known.hashes != hashes:
                known = None
            if known is not None and known.usage is usage:
                continue
            if not controller.may_read_data():
                continue
            self._owed = True
            self._ask(name, controller, _Sized(hashes, usage), known)
            return

    def _ask(
        self,
        name: str,
        controller: TuiController,
        asked: _Sized,
        known: _Sized | None,
    ) -> None:
        def wanted() -> bool:
            return self.shown and self._parts.get(name) == asked.hashes

        def done(answer: Any, error: Exception | None) -> None:
            if error is not None:
                self._sized[name] = asked._replace(failed=True)
            elif answer[1] is not None:
                basis, report = answer
                self._sized[name] = asked._replace(basis=basis, report=report)

        kept = None if known is None or known.failed else known
        work = partial(_size, controller, asked.hashes, kept, wanted)
        self.stage.read(work, done)

    def _sizes(self) -> tuple[DeleteFilesReport | None, bool]:
        """What the targeted instances answered, as one report, once each
        has, and whether one could not be read."""
        targets = self._targets()
        reports = []
        failed = False
        for name, hashes in targets.items():
            known = self._sized.get(name)
            if known is None or known.hashes != hashes:
                continue
            failed = failed or known.failed
            if known.report is not None:
                reports.append(known.report)
        if len(reports) < len(targets):
            return None, failed
        return reports_together(reports), failed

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
            area = Tile(2, _TOP, max(0, width - 4), max(0, height - _AROUND))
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
        if self._usage is None:
            failure = self._failure()
            if failure is None:
                frame.write(3, _TOP + 2, "Reading the library", self._faint())
            else:
                x = frame.write(3, _TOP + 2, "!", frame.palette.warning)
                why = clipped(visible(failure), frame.width - x - 3)
                frame.write(x + 1, _TOP + 2, why)
            return []
        if not self._folders:
            empty = "Reading the library" if self._missing else "No torrent yet"
            frame.write(3, _TOP + 2, empty, frame.palette.soft)
            return []
        self._mark()
        zones = self._draw_tabs(frame)
        zones += self._draw_map(frame)
        self._draw_legend(frame)
        for column in range(frame.width):
            frame.put(column, frame.height - 9, "─", frame.palette.rule)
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
        unknown = sum(folder.unknown for folder in self._folders)
        tabs = [("Whole Disk", measured(usage.size, unknown))]
        tabs += [
            (folder.label, measured(folder.size, folder.unknown))
            for folder in self._folders
        ]
        widths = [max(width_of(name), width_of(size)) for name, size in tabs]
        current = self._number()
        inside = self._here_folder()
        # Scrolled as little as shows the current tab.
        start, used = current, widths[current]
        while start and used + widths[start - 1] + 4 <= frame.width - 4:
            start -= 1
            used += widths[start] + 4
        zones: list[Zone] = []
        x = 2
        if start:
            frame.write(0, 2, "‹", palette.faint)
        for number in range(start, len(tabs)):
            name, size = tabs[number]
            width = min(widths[number], frame.width - 4)
            if x + width > frame.width - 2:
                frame.write(frame.width - 1, 2, "›", palette.faint)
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
            x += width + 4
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
            self._draw_block(frame, block, *look, moi, chosen)
            name = named.get(number)
            if block.rest or name is not None or moi:
                said = self._draw_name(
                    frame, block, shared.get(name or "", ""), moi
                )
                said_here = said_here or (moi and said)
            if block.unread:
                # A name leaves the first row free.
                mark = block.tile.x + max(0, block.tile.width - 2)
                frame.write(mark, block.tile.y, UNREAD[0], bold=True)
            if chosen:
                frame.write(block.tile.x, block.tile.y, "✓", bold=True)
            x, y, width, height = block.tile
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
                found[number] = visible(block.torrents[0].name)
        return found

    def _draw_block(
        self,
        frame: Frame,
        block: Block,
        kind: Kind,
        rates: tuple[int, int],
        moi: bool,
        chosen: bool,
    ) -> None:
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
            part = 0.85 if moi and small else 0.55
            colour = mix(colour, palette.text, part)
        full = _SPARSE if block.rest or kind is Kind.STOPPED else _FULL
        # What is not on disk yet is drawn with fewer dots, and dimmer.
        done = filled(block, width)
        if done is None:
            full, done = _SPARSE, width
        hollow = _SPARSE if full == _FULL else _THIN
        dimmed = mix(palette.background, colour, 0.55)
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
        self, frame: Frame, block: Block, shared: str, moi: bool
    ) -> bool:
        """Write what a block is inside it. `False` when it does not fit."""
        x, y, width, height = block.tile
        if width < 3 or height < 1:
            return False
        if block.rest:
            count = counted(len(block.torrents))
            name = f"{count} smaller"
            if block.size is None:
                name = f"{count} of unknown size"
        else:
            name = visible(block.torrents[0].name)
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
        size = measured(block.size, block.unknown)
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
            name = clipped(visible(block.torrents[0].name), 40)
        size = measured(block.size, block.unknown)
        length = width_of(name) + width_of(size) + 4
        x = max(2, min(x - 1, frame.width - 2 - length))
        y = y - 1 if y - 1 > _TOP else y + height
        end = frame.write(x, y, f" {name} ", bold=True)
        frame.write(end, y, f" {size} ", frame.palette.soft)

    def _draw_legend(self, frame: Frame) -> None:
        palette, row = frame.palette, frame.height - 11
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
            report, failed = self._sizes()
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
        )
        if grouped:
            # The disk of one which does not answer says nothing of now.
            free = {
                member.name: _free(member.state) if member.answering else ()
                for member in together.members(self.stage)
            }
            disk = addition_together(
                target, library, free, report, failed=failed
            )
        else:
            disk = addition(
                target, library, _free(state), report, failed=failed
            )
        return what, disk

    def _draw_frame(self, frame: Frame) -> None:
        """Below, on the left what it is, on the right the sum: what is free,
        what deleting frees, what would then be free."""
        found = self._cards()
        if found is None:
            return
        what, disk = found
        palette, y = frame.palette, frame.height - 8
        wide = 36 + min(24, max(0, frame.width - 120) // 3)
        right = frame.width - 2 - wide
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
        phrase = what.phrase
        if width_of(phrase) > large - 2:
            phrase = f"{phrase.split('. ')[0].rstrip('.')}."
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
        grouped = together.shown(self.stage)
        if here is None:
            add = Hint("+", "Add", off=grouped)
            return (add, None, Hint("?", "Help"))
        opens = "Torrents"
        number = self._here_folder()
        if number is not None:
            label = self._folders[number - 1].label
            opens = f"Open {clipped(label, 12)}"
        back = self._view is not None or bool(self._selected())
        return (
            Hint("↑↓←→", "Move"),
            Hint(BOTH_TABS, "Folder"),
            Hint("enter", opens),
            *([Hint("esc", "Back")] if back else ()),
            None,
            Hint("space", "Select"),
            Hint("a", "Actions", off=grouped),
            None,
            Hint("?", "Help"),
        )

    def press_key(self, key: str) -> bool:
        self._lay()
        here = self._here
        if key == "escape":
            if self._selected():
                self._clear_selection()
            else:
                self._opener(0)()
        elif here is None:
            return False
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
        if together.refused(self.stage):
            return
        hashes = self.stage.state.selected_hashes or block.hashes
        library = self.stage.controller.library
        torrents = tuple(one for one in library if one.hash in hashes)
        if not torrents:
            return
        # A selection taken in another folder is not on this map.
        shown = frozenset().union(*(one.hashes for one in self._plan.blocks))
        tile = block.tile
        menu = torrent_menu(
            self.stage,
            Target(
                torrents,
                unshown=frozenset(one.hash for one in torrents) - shown,
                forget=self.stage.controller.clear_selection_for,
            ),
            at=lambda: (tile.x + tile.width + 1, tile.y + 1),
        )
        self.stage.show(menu)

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

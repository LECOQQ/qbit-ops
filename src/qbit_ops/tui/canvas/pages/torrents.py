"""The second tab: every torrent, the busiest first."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from qbit_core.features.shared_files import FreedEstimate
from qbit_core.features.status import StatusSnapshot
from qbit_core.features.trackers import normalize_tracker_host
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.query import Query, parse_query
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, mix, stepped
from qbit_ops.tui.canvas.figures import counted, rounded, short_time_left
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import Frame, clipped, tail_of, width_of
from qbit_ops.tui.canvas.listing import (
    Listing,
    View,
    draw_cursor,
    draw_flash,
    draw_position,
    draw_views,
    fade_end,
)
from qbit_ops.tui.canvas.pages.torrent_details import Detail, draw_detail
from qbit_ops.tui.canvas.pages.torrents_data import (
    ORDERS,
    VIEWS,
    Condition,
    Mood,
    Order,
    Suggestion,
    Trails,
    arranged,
    closest_word,
    condition,
    hidden_measure,
    known_values,
    percent,
    seconds_left,
    since,
    suggestions,
    views_of,
    without_addresses,
)
from qbit_ops.tui.canvas.stage import MOVING, Page, Stage
from qbit_ops.tui.canvas.strokes import bar, figure, wave
from qbit_ops.tui.canvas.typed import typed
from qbit_ops.tui.canvas.window import draw_box, highlight
from qbit_ops.tui.canvas.windows.change import Target
from qbit_ops.tui.canvas.windows.filters import FiltersWindow
from qbit_ops.tui.canvas.windows.sort import SortWindow
from qbit_ops.tui.canvas.windows.torrent_menu import (
    copy_hashes,
    torrent_menu,
)
from qbit_ops.tui.data import TrackerReading
from qbit_ops.tui.formatting import visible

_TOP = 5
#: Seconds a line which just changed takes to fade back.
_FLASH = 1.4
#: The rate that fills the wave of a torrent hardly moving.
_QUIET_RATE = 128 * 1024
_SEARCH_WIDTH = 42
#: Far past any search written by hand. A longer text is refused whole: a
#: filter cut short keeps other torrents than the one asked for.
_LONGEST_SEARCH = 4_096
#: From so many torrents, a search waits until the typing pauses.
_LARGE, _PAUSE = 2_000, 0.15

#: The orders a column shows, from left to right.
_COLUMNS = ("name", "size", "activity", "ratio", "seeds", "category")
#: Those the same column as the activity shows.
_STATES = ("activity", "state", "progress")
#: Those shown in the place of the waves.
_HIDDEN = ("added_on", "seeding_time", "wasted", "freed")


@dataclass(frozen=True)
class _Columns:
    """Where each column starts, or ends when it holds figures. A wider
    window goes to the names first, then to the waves."""

    name: int
    wave: int
    width: int

    @classmethod
    def of(cls, width: int) -> _Columns:
        more = max(0, width - 120)
        waves = 10 + min(36, more * 9 // 20)
        return cls(name=47 + more - waves, wave=waves, width=width)

    @property
    def size_end(self) -> int:
        return self.name + 14

    @property
    def state(self) -> int:
        return self.name + 17

    @property
    def flow(self) -> int:
        return self.name + 40

    @property
    def rate_end(self) -> int:
        return self.width - 24

    @property
    def ratio_end(self) -> int:
        return self.width - 17

    @property
    def seeds_end(self) -> int:
        return self.width - 11

    @property
    def category(self) -> int:
        return self.width - 10


class TorrentsPage(Page):
    title = "Torrents"
    keys = (
        ("Move", "↑ ↓"),
        ("Sort by Column", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("Details", "enter"),
        ("Clear", "esc"),
        None,
        ("Filters", "f"),
        ("Sort", "s"),
        ("Copy Hash", "h"),
        ("Read Again", "r"),
        None,
        ("Select", "space"),
        ("Select All Shown", "ctrl a"),
        ("Deselect", "ctrl d"),
        ("Actions", "a"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self.typing = False
        self.order, self.reverse = ORDERS[0], False
        self._view = 0
        self._status: StatusSnapshot | None = None
        self._listing = Listing()
        self._menu_left = _Columns.of(120).name + 6
        self._torrents: dict[str, TorrentSnapshot] = {}
        self._views: dict[str, tuple[bool, ...]] = {}
        self._counts = [0] * len(VIEWS)
        self._trails = Trails()
        #: The torrent last read again, and when: its line flashes.
        self._reread: tuple[frozenset[str], float] = (frozenset(), 0.0)
        self._text = ""
        self._refused = False
        self._search_at = float("inf")
        #: The text in force, and the torrents its filters keep.
        self._query = Query()
        self._matching: frozenset[str] | None = None
        #: How many torrents a tracker filter could not judge.
        self._unread = 0
        #: Made when first drawn, dropped when what they come from moves.
        self._known: Mapping[str, tuple[str, ...]] | None = None
        self._suggested: tuple[Suggestion, ...] | None = None
        self._closest: str | None = None
        #: The reading the states, the views and the order come from.
        self._trackers: TrackerReading | None = None
        #: What the order by space freed comes from.
        self._estimate: FreedEstimate | None = None
        #: A reading arrived that the list does not follow yet.
        self._stale = False
        #: What an action would touch. A filter hides a selected torrent,
        #: it never drops it: the count says how many are not shown.
        self.selected: set[str] = set()
        #: The selection whose delete was last asked to be sized.
        self._sized_of: frozenset[str] = frozenset()
        self._sized: tuple[str, ...] = ()
        self._library: dict[str, TorrentSnapshot] = {}
        self._listed_of = 0
        self._selected_of: tuple[int, int] | None = None
        #: The detail of the torrent under the cursor is on the right.
        self.opened = False
        self._detail: Detail | None = None

    def carry(self, previous: Page) -> None:
        assert isinstance(previous, TorrentsPage)
        self.order, self.reverse = previous.order, previous.reverse
        self._view, self._text = previous._view, previous._text
        # The search is held by the controller, which is another one.
        self._search_at = self.stage.now

    # -- the list ------------------------------------------------------------

    def advance(self, dt: float) -> None:
        status = self.stage.state.status
        new = status is not None and status is not self._status
        self._keep_to_one_instance(new)
        if new:
            self._status = status
            library = self.stage.controller.library
            self._library = {one.hash: one for one in library}
            self._forget_gone()
            self._trails.record(library)
        trackers = self.stage.state.trackers.current
        if new or trackers is not self._trackers:
            self._trackers, self._known = trackers, None
            self._suggested = self._closest = None
            self._stale = True
        estimate = self.stage.state.estimate.current
        if estimate is not self._estimate:
            self._estimate = estimate
            self._stale = True
        # A tab not shown costs no pass over the library.
        if self._stale and self.shown:
            self._stale = False
            self._sort_into_views()
            if self._query.filters:
                self._match()
            if self._status is not None:
                self._arrange()
        if self.shown and self.stage.now >= self._search_at:
            self._search_at = float("inf")
            self._apply()
            self._listing.reset()
            self._arrange()
        if self.opened and self.shown:
            self._read_detail()

    def wants_estimate(self) -> bool:
        return self.order.field == "freed"

    def _sort_into_views(self) -> None:
        self._views = {
            key: views_of(one, self._trackers)
            for key, one in self._library.items()
        }
        self._counts = [
            sum(shown[view] for shown in self._views.values())
            for view in range(len(VIEWS))
        ]

    def _apply(self) -> None:
        """Words go to the search of the state, filters are kept here."""
        self._match()
        self.stage.controller.set_search(" ".join(self._query.words))
        self._suggested = self._closest = None

    def _match(self) -> None:
        """What the filters keep of the library as it now is. The words
        need nothing: a refresh searches them again by itself."""
        query = self._parse(self._text.strip())
        self._query = query
        self._matching = (
            self.stage.controller.torrents_matching(query)
            if query.filters
            else None
        )
        reading = self.stage.state.trackers.current
        self._unread = 0
        if query.needs_trackers and reading is not None:
            self._unread = len(self._library.keys() - reading.active.keys())

    def _parse(self, text: str) -> Query:
        return parse_query(
            text,
            known=self._values(),
            now=datetime.now().astimezone(),
            tracker_host=normalize_tracker_host,
        )

    def _values(self) -> Mapping[str, tuple[str, ...]]:
        if self._known is None:
            reading = self.stage.state.trackers.current
            hosts = None if reading is None else reading.hosts
            library = self._library.values()
            self._known = known_values(library, hosts)
        return self._known

    def _count_each(self, offered: Sequence[str]) -> list[int | None]:
        queries = [self._parse(token) for token in offered]
        unread = self.stage.state.trackers.current is None
        counts = self.stage.controller.torrents_counts(queries)
        return [
            None if unread and query.needs_trackers else count
            for query, count in zip(queries, counts, strict=True)
        ]

    def _suggestions(self) -> tuple[Suggestion, ...]:
        if self._suggested is None:
            self._suggested = suggestions(
                self._text, self._values(), self._count_each
            )
        return self._suggested

    def _keep_to_one_instance(self, listed: bool) -> None:
        """A selection never follows to another instance, not even one
        that holds the same torrents."""
        generation = self.stage.controller.connection_generation
        if listed:
            self._listed_of = generation
        if (generation, self._listed_of) != self._selected_of:
            self._selected_of = (generation, self._listed_of)
            self.selected.clear()
            self.opened, self._detail = False, None

    def _read_detail(self) -> None:
        """Ask what the list does not hold, for the torrent the cursor is
        on. A read already under way is waited for, then this one asked."""
        current = self._listing.current
        if current is None:
            return
        if self._detail is None or self._detail.key != current:
            self._detail = Detail(current)
        detail = self._detail
        if not detail.due:
            return

        def done(answer: Any, error: Exception | None) -> None:
            detail.take(answer, error, self.stage.now)

        work = partial(self.stage.controller.collect_torrent_detail, current)
        detail.due = not self.stage.read(work, done)

    def _forget_gone(self) -> None:
        gone = self.selected - self._library.keys()
        if gone:
            self.selected -= gone
            self.stage.warn(
                f"{counted(len(gone))} selected, now gone from the library"
            )

    def pace(self) -> float:
        waits = self._search_at < float("inf")
        owed = self.opened and self._detail is not None and self._detail.due
        return MOVING if waits or owed or self._flash()[1] else super().pace()

    def _flash(self) -> tuple[frozenset[str], float]:
        """The torrents just changed or read again, and how bright their
        lines still are."""
        notice = self.stage.notice
        changed, since = self._reread
        if notice is not None and notice.changed and notice.since >= since:
            changed, since = notice.changed, notice.since
        if self.stage.calm or not changed:
            return frozenset(), 0.0
        left = 1.0 - (self.stage.now - since) / _FLASH
        return changed, stepped(left)

    def _arrange(self) -> None:
        found = self.stage.state.visible
        keeps = self._matching
        torrents = arranged(
            [
                torrent
                for torrent in (found.matched if found else ())
                if self._views[torrent.hash][self._view]
                and (keeps is None or torrent.hash in keeps)
            ],
            self.order,
            reverse=self.reverse,
            trackers=self._trackers,
            freed=self._estimate and self._estimate.freed,
        )
        self._torrents = {torrent.hash: torrent for torrent in torrents}
        self._listing.show(tuple(self._torrents))
        if self.opened:
            self._pin()

    def _pin(self) -> None:
        """An open detail stays on its torrent however the list is sorted,
        until the operator moves."""
        self._listing.followed = self._listing.current

    @property
    def followed(self) -> str | None:
        return self._listing.followed

    def sort_by(
        self, order: Order, *, reverse: bool = False, follow: str | None = None
    ) -> None:
        self.order, self.reverse = order, reverse
        self._listing.reset(follow)
        self._arrange()

    def open_on(self, key: str) -> None:
        """Every torrent, the cursor on the one of hash `key`, or what the
        search `tracker:…` holds when `key` is one."""
        self._view = 0
        self.search(key if key.startswith("tracker:") else "", pause=0)
        if self._views.get(key, (False,))[-1]:
            self._show_view(VIEWS.index("Needs you"))
        if key in self._torrents:
            self._listing.go_to(self._listing.keys.index(key))

    def _show_view(self, number: int) -> None:
        self._view = number % len(VIEWS)
        self._listing.reset()
        self._arrange()

    @property
    def text(self) -> str:
        """What the search holds, words and filters."""
        return self._text

    @property
    def found(self) -> int:
        return len(self._torrents)

    @property
    def held(self) -> int:
        return len(self._library)

    @property
    def notice(self) -> str:
        """What the search does not do, empty when it does all it says."""
        if self._refused:
            return "! Too long: not applied"
        query, said = self._query, []
        if query.ignored:
            said.append(f"! Not understood: {' '.join(query.ignored)}")
        if query.needs_trackers and self._trackers is None:
            said.append("! Trackers not read yet")
        if self._unread:
            many = "s" if self._unread > 1 else ""
            unread = f"{counted(self._unread)} torrent{many}"
            said.append(f"! Trackers unread: {unread}")
        if query.prefixed:
            said.append(f"Starts with: {' '.join(query.prefixed)}")
        return visible("  ".join(said))

    def values(self, key: str) -> Sequence[str]:
        return self._values().get(key, ())

    def search(self, text: str, *, pause: float | None = None) -> None:
        """Replace the text. A large library waits for the typing to
        pause, unless `pause` says otherwise. A text too long changes
        nothing, and `notice` says it."""
        self._refused = len(text) > _LONGEST_SEARCH
        if self._refused:
            return
        if pause is None:
            pause = _PAUSE if len(self._views) >= _LARGE else 0.0
        self._text = text
        self._search_at = self.stage.now + pause
        self.advance(0)

    def apply_pending(self) -> None:
        """Apply a search still waiting: what is kept, offered or done
        next is about the text as it stands."""
        if self._search_at < float("inf"):
            self._search_at = self.stage.now
            self.advance(0)

    # -- the image -----------------------------------------------------------

    def draw(self, frame: Frame) -> list[Zone]:
        if self._status is None:
            return []
        columns, listing = _Columns.of(frame.width), self._listing
        # Beside the names, where the menu of actions opens.
        self._menu_left = columns.name + 6
        listing.fit(frame.height - 14)
        current = listing.current
        # The detail takes the right of the page, the list what is left.
        large = frame.width
        if self.opened and current is not None:
            large -= 44 + min(24, (frame.width - 120) // 4)
        narrow = large < frame.width
        views = [
            View(title, count, alarms=title == "Needs you")
            for title, count in zip(VIEWS, self._counts, strict=True)
        ]
        zones = draw_views(frame, 2, views, self._view, self._show_view)
        zones += self._draw_search(frame)
        zones += self._draw_titles(frame, columns, narrow)
        words = self.stage.state.search.casefold().split()
        changed, glow = self._flash()
        for y, line in enumerate(listing.shown, start=_TOP):
            torrent = self._torrents[listing.keys[line]]
            here = line == listing.cursor
            if here:
                draw_cursor(frame, y, large)
            if glow and torrent.hash in changed:
                draw_flash(frame, y, large, glow)
            self._draw_torrent(
                frame, columns, y, torrent, here, words, narrow=narrow
            )
            if torrent.hash in self.selected:
                frame.write(1, y, "●", frame.palette.text)
            zones.append(
                Zone(
                    0,
                    y,
                    large,
                    y + 1,
                    lambda line=line: listing.go_to(line),
                )
            )
        fade_end(frame, listing, _TOP, large)
        draw_position(frame, listing, frame.height - 8, large)
        self._draw_left_out(frame, frame.height - 8, narrow)
        y = frame.height - 7
        if self.selected:
            self._draw_selection(frame, y)
            y += 1
        if current is None:
            self._draw_nothing(frame)
            return zones + self._draw_suggestions(frame)
        torrent = self._torrents[current]
        self._draw_details(frame, y, torrent, large)
        if narrow:
            detail = self._detail
            if detail is None or detail.key != current:
                detail = Detail(current)
            trail = self._trails.of(current)
            draw_detail(
                frame, large + 1, torrent, detail, trail, self.stage.now
            )
        return zones + self._draw_suggestions(frame)

    def _draw_left_out(self, frame: Frame, y: int, narrow: bool) -> None:
        """What the search does not do, else what to do with what it
        keeps."""
        palette, said, x = frame.palette, self.notice, 2
        if said:
            shown = clipped(said, frame.width // 2)
            x = frame.write(3, y, f" {shown} ", palette.warning)
            if said.startswith("!"):
                return
        shown = len(self._torrents)
        left_out = 0 < shown < len(self._library)
        if left_out and not self.selected and not narrow:
            x = frame.write(x, y, " ctrl a ", palette.soft, bold=True)
            these = f"These {counted(shown)}" if shown > 1 else "It"
            frame.write(x, y, f"Select {these} ", palette.faint)

    def _draw_selection(self, frame: Frame, y: int) -> None:
        """What an action would touch, shown or not."""
        palette = frame.palette
        said = f"{counted(len(self.selected))} selected"
        x = frame.write(2, y, said, palette.text, bold=True)
        hidden = sum(key not in self._torrents for key in self.selected)
        if hidden:
            said = f"({counted(hidden)} not shown)"
            x = frame.write(x + 2, y, said, palette.warning)
        size = sum(max(0, self._library[key].size) for key in self.selected)
        said, freed = format_bytes(size), self._freed()
        if freed == said:
            said = f"{said} to free"
        elif freed is not None:
            said = f"{said}, {freed} to free"
        frame.write(x + 3, y, said, palette.faint)

    def wants_freed(self) -> tuple[str, ...]:
        if self.selected != self._sized_of:
            self._sized_of = frozenset(self.selected)
            self._sized = tuple(sorted(self._sized_of))
        return self._sized

    def _freed(self) -> str | None:
        """What deleting the selection with its files frees, `None` while
        nothing read says it."""
        read = self.stage.state.freed.current
        if read is None or read[0] != self.wants_freed():
            return None
        report = read[1]
        if not report.freed_bytes:
            # "At least nothing" would say nothing.
            unknown = report.freed_bytes is None or report.freed_is_minimum
            return None if unknown else "nothing"
        least = "≥ " if report.freed_is_minimum else ""
        return f"{least}{format_bytes(report.freed_bytes)}"

    def _draw_nothing(self, frame: Frame) -> None:
        palette = frame.palette
        if not self._counts[0]:
            frame.write(3, _TOP + 2, "No torrent yet", palette.soft)
            return
        x = frame.write(3, _TOP + 2, "Nothing matches.", palette.soft)
        if self._closest is None:
            library = self._library.values()
            self._closest = closest_word(self._query.words, library)
        if self._closest:
            x = frame.write(x + 1, _TOP + 2, "Did you mean", palette.faint)
            frame.write(x + 1, _TOP + 2, f"{visible(self._closest)}?")
        if self._text or self._view:
            said = "esc shows them all again"
            frame.write(3, _TOP + 4, said, palette.faint)

    def _draw_titles(
        self, frame: Frame, columns: _Columns, narrow: bool
    ) -> list[Zone]:
        palette, zones = frame.palette, []
        order = self.order.field
        order = "activity" if order in _STATES else order
        # An order without a column of its own is titled over the waves.
        hidden = "" if order in _COLUMNS else order
        flow = self.order.label if hidden else "Flow"
        # The last columns touch: the arrow of one needs room on its left.
        last = 2 if order == "category" else 0
        ratio_end = columns.ratio_end - (2 if order == "seeds" else last)
        for title, x, ends, field in (
            ("Name", 3, False, "name"),
            ("Size", columns.size_end, True, "size"),
            ("State", columns.state, False, "activity"),
            (flow, columns.flow, False, hidden),
            ("Ratio", ratio_end, True, "ratio"),
            ("Seeds", columns.seeds_end - last, True, "seeds"),
            ("Category", columns.category - last, False, "category"),
        ):
            if narrow and field not in ("name", "size", "activity"):
                continue
            sorts = field == order
            said = f"{title} {'↑' if self.reverse else '↓'}" if sorts else title
            x -= width_of(said) if ends else 0
            ink = palette.soft if sorts else palette.faint
            end = frame.write(x, 4, said, ink)
            if field:
                zones.append(
                    Zone(
                        x,
                        4,
                        end,
                        5,
                        lambda field=field: self._press_title(field),
                    )
                )
        return zones

    def _press_title(self, field: str) -> None:
        """Pressing the title of the order in force turns it around."""
        order = next(one for one in ORDERS if one.field == field)
        self.sort_by(order, reverse=order is self.order and not self.reverse)

    def _draw_torrent(
        self,
        frame: Frame,
        columns: _Columns,
        y: int,
        torrent: TorrentSnapshot,
        here: bool,
        words: Sequence[str],
        *,
        narrow: bool,
    ) -> None:
        palette, state = frame.palette, condition(torrent, self._trackers)
        faint = palette.soft if here else palette.faint
        # A tracker's trouble is said in the state: it lights nothing else.
        lively = condition(torrent).mood is not Mood.QUIET
        ink = palette.text if lively or here else palette.soft
        if words:
            ink = palette.soft
        name = clipped(visible(torrent.name), columns.name)
        frame.write(3, y, name, ink, bold=here)
        for word in words:
            at = name.casefold().find(word)
            if at >= 0:
                start = 3 + width_of(name[:at])
                found = name[at : at + len(word)]
                frame.write(start, y, found, palette.text, bold=True)
        size = format_bytes(torrent.size) if torrent.size > 0 else "unknown"
        figure(
            frame,
            columns.size_end,
            y,
            rounded(size),
            palette.soft,
            unit_ink=faint,
        )
        self._draw_state(frame, columns, y, torrent, state, faint)
        if narrow:
            return
        self._draw_flow(frame, columns, y, torrent, faint)
        ink = palette.soft if lively else faint
        frame.write_right(columns.ratio_end, y, f"{torrent.ratio:.2f}", ink)
        seeds = torrent.swarm_seeds
        said = "?" if seeds is None else counted(seeds)
        ink = palette.warning if state.word == "No seeds" else faint
        frame.write_right(columns.seeds_end, y, said, ink)
        room = columns.width - columns.category
        category = clipped(visible(torrent.category), room)
        frame.write(columns.category, y, category, faint)

    def _draw_state(
        self,
        frame: Frame,
        columns: _Columns,
        y: int,
        torrent: TorrentSnapshot,
        state: Condition,
        faint: Colour,
    ) -> None:
        palette, x = frame.palette, columns.state
        if state.word == "Downloading":
            bar(frame, x, y, 9, torrent.progress, palette.download)
            frame.write_right(x + 14, y, percent(torrent.progress))
            left = seconds_left(torrent)
            if left is not None:
                said = short_time_left(left)
                figure(frame, x + 21, y, said, palette.soft, unit_ink=faint)
            return
        if state.mood in (Mood.WARNING, Mood.ERROR):
            ink = palette.warning
            if state.mood is Mood.ERROR:
                ink = palette.error
            x = frame.write(x, y, state.mood.value, ink, bold=True) + 1
        quiet = state.mood is Mood.QUIET
        frame.write(x, y, state.word, faint if quiet else palette.soft)

    def _draw_flow(
        self,
        frame: Frame,
        columns: _Columns,
        y: int,
        torrent: TorrentSnapshot,
        faint: Colour,
    ) -> None:
        if self.order.field in _HIDDEN:
            said = hidden_measure(
                torrent,
                self.order.field,
                datetime.now().astimezone(),
                self._estimate,
            )
            # A figure, or the least it can be, is read: words step back.
            measured = said.removeprefix("≥ ")[:1].isdigit()
            ink = frame.palette.soft if measured else faint
            frame.write(columns.flow, y, said, ink)
            return
        receives = torrent.download_rate > 0
        rate = torrent.download_rate if receives else torrent.upload_rate
        if rate <= 0:
            return
        wave(
            frame,
            columns.flow,
            y,
            columns.wave,
            self._trails.of(torrent.hash),
            above=0 if receives else 1,
            below=1 if receives else 0,
            floor=_QUIET_RATE,
        )
        palette = frame.palette
        ramp = palette.download if receives else palette.upload
        x = columns.flow + columns.wave + 1
        frame.write(x, y, "↓" if receives else "↑", mix(faint, ramp[1], 0.7))
        glow = min(1.0, 0.45 + 0.8 * strength(rate, 9 * 1024**2))
        said = rounded(format_byte_rate(rate).replace("iB/s", ""))
        ink = mix(faint, ramp[1], glow)
        figure(frame, columns.rate_end, y, said, ink, unit_ink=faint)

    def _draw_details(
        self, frame: Frame, y: int, torrent: TorrentSnapshot, large: int
    ) -> None:
        """The torrent under the cursor, and why it is where it is."""
        palette, state = frame.palette, condition(torrent, self._trackers)
        narrow = large < frame.width
        room = large - 4 if narrow else frame.width * 3 // 5
        frame.write(
            2,
            y,
            clipped(visible(torrent.name), room),
            bold=not self.selected,
        )
        ink = {Mood.WARNING: palette.warning, Mood.ERROR: palette.error}.get(
            state.mood, palette.soft
        )
        frame.write(2, y + 1, clipped(state.why, room), ink)
        if narrow:
            return
        added = since(torrent.added_at, datetime.now().astimezone())
        hosts = self._trackers and self._trackers.hosts.get(torrent.hash)
        facts = [
            ", ".join(map(visible, hosts or ())),
            visible(torrent.save_path or ""),
            f"added {added}" if torrent.added_at else "",
            *map(visible, sorted(torrent.tags)),
        ]
        said = clipped("   ".join(filter(None, facts)), room)
        frame.write(2, y + 2, said, palette.faint)
        trail = self._trails.of(torrent.hash)
        if trail:
            width = 40 + min(40, (frame.width - 120) // 2)
            above = 1 if torrent.progress < 1 else 4
            wave(
                frame,
                frame.width - 2 - width,
                frame.height - 7,
                width,
                trail,
                above=above,
                below=4 - above,
                floor=_QUIET_RATE,
            )

    # -- search ----------------------------------------------------------------

    def _draw_search(self, frame: Frame) -> list[Zone]:
        palette, text = frame.palette, self._text
        x, y = frame.width - 2 - _SEARCH_WIDTH, 2
        active = self.typing or bool(text)
        frame.paint(
            x,
            y,
            _SEARCH_WIDTH,
            palette.cursor if self.typing else palette.panel,
        )
        ink = palette.text if active else palette.faint
        frame.write(x + 1, y, "/", ink, bold=active)
        zones = [Zone(x, y, x + _SEARCH_WIDTH, y + 1, self._start_typing)]
        if not active:
            end = frame.write(x + 3, y, "Search", palette.faint)
            for key, name, press in (
                ("f", "Filters", self._open_filters),
                ("s", "Sort", self._open_orders),
            ):
                start = end + 5
                frame.write(start, y, key, bold=True)
                end = frame.write(start + 2, y, name, palette.faint)
                zones.append(Zone(start, y, end, y + 1, press))
            return zones
        found = counted(len(self._listing.keys))
        room = _SEARCH_WIDTH - 6 - width_of(found)
        end = x + 3
        # A filter stands apart from a word: its key is told more quietly.
        for part in re.split("( +)", tail_of(typed(text), room)):
            key, colon, value = part.partition(":")
            if colon:
                end = frame.write(end, y, key + colon, palette.soft)
            end = frame.write(end, y, value if colon else part)
        if self.typing:
            frame.write(end, y, "▏")
        ink = palette.soft if self.typing else palette.faint
        frame.write_right(x + _SEARCH_WIDTH - 1, y, found, ink)
        return zones

    def _draw_suggestions(self, frame: Frame) -> list[Zone]:
        found = self._suggestions() if self.typing else ()
        if not found:
            return []
        palette = frame.palette
        x, y = frame.width - 2 - _SEARCH_WIDTH, 3
        draw_box(frame, x, y, _SEARCH_WIDTH, len(found), palette.border)
        zones = []
        for number, one in enumerate(found):
            row, here = y + 1 + number, number == 0
            if here:
                highlight(frame, x + 1, row, _SEARCH_WIDTH - 2)
            ink = palette.text if here else palette.soft
            said = clipped(visible(one.shown), _SEARCH_WIDTH // 2)
            frame.write(x + 3, row, said, ink, bold=here)
            ink = palette.soft if here else palette.faint
            note = clipped(visible(one.note), _SEARCH_WIDTH // 2 - 6)
            frame.write_right(x + _SEARCH_WIDTH - 3, row, note, ink)
            press = partial(self._complete, one)
            zones.append(Zone(x, row, x + _SEARCH_WIDTH, row + 1, press))
        return zones

    def _complete(self, suggestion: Suggestion) -> None:
        self.search(suggestion.completed, pause=0)

    def _start_typing(self) -> None:
        self.typing = True
        self._suggested = None

    def _open_filters(self) -> None:
        self.typing = False
        self.stage.show(FiltersWindow(self.stage, self))

    def leave(self) -> None:
        self.typing = False

    def _type(self, key: str) -> None:
        if key in ("enter", "tab"):
            self.apply_pending()
        if key == "enter":
            self.typing = False
        elif key == "escape":
            self.typing = False
            self.search("", pause=0)
        elif key == "tab":
            found = self._suggestions()
            if found:
                self._complete(found[0])
        elif key == "backspace":
            self.search(self._text[:-1])
        elif key == "space":
            self.search(f"{self._text} ")
        elif len(key) == 1:
            self.search(self._text + key)
        else:
            self._listing.press_key(key)

    def paste(self, text: str) -> None:
        line = text.strip().partition("\n")[0]
        self.search(without_addresses(self._text + line), pause=0)

    # -- keys ----------------------------------------------------------------

    def _open_orders(self) -> None:
        self.stage.show(SortWindow(self.stage, self))

    def hints(self) -> Sequence[Hint | None]:
        if self.typing:
            complete = [Hint("tab", "Complete")] if self._suggestions() else []
            return (
                Hint("↑↓", "Move"),
                *complete,
                Hint("enter", "Keep"),
                Hint("esc", "Clear"),
            )
        current = self._listing.current is not None
        copies = "Copy Hashes" if len(self.selected) > 1 else "Copy Hash"
        move, views = Hint("↑↓", "Move"), Hint(BOTH_TABS, "View")
        select = [Hint("space", "Select")] if current else []
        details = [Hint("enter", "Details")] if current else []
        acts = [Hint("a", "Actions")] if current or self.selected else []
        end = (None, Hint("?", "Help"), Hint("q", "Quit"))
        way = self._way_back()
        back = [] if way is None else [Hint("esc", way[0])]
        read = [Hint("r", "Read Again")] if current else []
        if self.opened and current:
            hashes = Hint("h", copies)
            return (move, views, *back, None, *read, hashes, *acts, *end)
        if self.selected:
            return (
                move,
                views,
                *back,
                None,
                *read,
                *select,
                Hint("h", copies),
                *acts,
                *end,
            )
        away = bool(self._text or self._view)
        return (
            move,
            Hint("←→", "Sort"),
            views,
            *details,
            *back,
            None,
            *read,
            *select,
            *acts,
            *(() if away else (Hint("+", "Add"),)),
            *end,
        )

    def press_key(self, key: str) -> bool:
        if self.typing:
            self._type(key)
        elif key in ("left", "right"):
            self._sort_by_neighbour(1 if key == "right" else -1)
        elif key in ("tab", "shift+tab"):
            self._show_view(self._view + (1 if key == "tab" else -1))
        elif key == "/":
            self._start_typing()
        elif key == "s":
            self._open_orders()
        elif key == "f":
            self._open_filters()
        elif key == "space":
            self._select()
        elif key == "ctrl+a":
            self._select_all_shown()
        elif key == "ctrl+d":
            self.selected.clear()
        elif key == "enter" and self._listing.current is not None:
            self._toggle_detail()
        elif key == "r" and self.opened and self._detail is not None:
            self._detail.due, self._detail.read_at = True, None
            self.advance(0)
        elif key == "r" and self._listing.current is not None:
            self._reread = frozenset({self._listing.current}), self.stage.now
            self.stage.refresh()
        elif key in ("h", "a"):
            (self._copy_hashes if key == "h" else self._open_actions)()
        elif key == "escape":
            way = self._way_back()
            if way is not None:
                way[1]()
        else:
            return self._listing.press_key(key)
        return True

    def _way_back(self) -> tuple[str, Callable[[], None]] | None:
        """What `esc` undoes now, as announced: one thing at a time, and
        nothing that has no effect to be seen."""
        narrowed = bool(self._text or self._view)
        if self.opened and self._listing.current is not None:
            return "Close", self._close_detail
        # Nothing to show: what hides goes first, the selection stays.
        if self.selected and (self._torrents or not narrowed):
            return "Deselect", self.selected.clear
        if narrowed:
            return "Back", self._show_all
        return None

    def _toggle_detail(self) -> None:
        self.opened, self._detail = not self.opened, None
        if self.opened:
            self._pin()
        self.advance(0)

    def _close_detail(self) -> None:
        self.opened, self._detail = False, None

    def _show_all(self) -> None:
        self._view = 0
        self.search("", pause=0)

    def reset(self) -> None:
        self.typing = False
        self.selected.clear()
        self._close_detail()
        # Before the search is applied: the list is then arranged once.
        self.order, self.reverse = ORDERS[0], False
        self._show_all()

    def aimed(self) -> tuple[str, ...]:
        """What an action is about: the selection, in the order of the
        library, else the torrent under the cursor. Actions read it here:
        `controller.state.selected_hashes` stays empty in the canvas."""
        if self.selected:
            return tuple(key for key in self._library if key in self.selected)
        current = self._listing.current
        return () if current is None else (current,)

    def _target(self) -> Target:
        """The torrents aimed at, those the filters hide counted."""
        hashes = self.aimed()
        unshown = frozenset(k for k in hashes if k not in self._torrents)
        torrents = tuple(self._library[key] for key in hashes)
        forget = self.selected.difference_update
        return Target(torrents, unshown, forget, self._rows_of)

    def _rows_of(self, hashes: Collection[str]) -> set[int]:
        """The lines of the screen the torrents of `hashes` are on."""
        listing = self._listing
        return {
            _TOP + line - listing.first
            for line in listing.shown
            if listing.keys[line] in hashes
        }

    def _copy_hashes(self) -> None:
        if self.aimed():
            copy_hashes(self.stage, self._target())

    def _open_actions(self) -> None:
        if not self.aimed():
            return
        row = _TOP + self._listing.cursor - self._listing.first
        menu = torrent_menu(
            self.stage,
            self._target(),
            at=lambda: (self._menu_left, row),
        )
        self.stage.show(menu)

    def _select(self) -> None:
        """The torrent under the cursor, then on to the next one."""
        if self._listing.current is not None:
            self.selected ^= {self._listing.current}
            self._listing.press_key("down")

    def _select_all_shown(self) -> None:
        if self.selected.issuperset(self._torrents):
            self.selected.difference_update(self._torrents)
        else:
            self.selected.update(self._torrents)

    def _sort_by_neighbour(self, step: int) -> None:
        field = self.order.field
        here = _COLUMNS.index(field) if field in _COLUMNS else 2
        field = _COLUMNS[(here + step) % len(_COLUMNS)]
        self.sort_by(next(one for one in ORDERS if one.field == field))

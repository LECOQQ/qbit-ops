"""The second tab: every torrent, the busiest first."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from operator import is_
from typing import Any

from qbit_core.features.shared_files import FreedEstimate
from qbit_core.features.status import StatusSnapshot
from qbit_core.features.trackers import normalize_tracker_host
from qbit_core.shared.parsers import (
    format_byte_rate,
    format_bytes,
    format_percentage,
)
from qbit_core.shared.query import Query, parse_query
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, mix, stepped
from qbit_ops.tui.canvas.figures import counted, rounded, short_time_left
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    tail_of,
    torrent_name,
    tracker_host,
    width_of,
)
from qbit_ops.tui.canvas.listing import (
    Listing,
    View,
    draw_cursor,
    draw_flash,
    draw_position,
    draw_views,
    fade_end,
)
from qbit_ops.tui.canvas.narrow import (
    TorrentColumns,
    small,
    torrent_columns,
    torrent_rows,
    view_gap,
)
from qbit_ops.tui.canvas.pages import torrents_small
from qbit_ops.tui.canvas.pages.torrent_details import (
    Detail,
    draw_detail,
    draw_small_detail,
)
from qbit_ops.tui.canvas.pages.torrents_data import (
    ORDERS,
    TOGETHER_ORDERS,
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
    offerable,
    seconds_left,
    since,
    suggestions,
    views_of,
    without_addresses,
)
from qbit_ops.tui.canvas.sizing import Sizing, by_instance, freed_words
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
        #: The instances on screen, and what each had listed when last seen.
        self._members: list[together.Member] = []
        self._statuses: tuple[StatusSnapshot | None, ...] = ()
        self._listing = Listing()
        self._menu_left = _Columns.of(120).name + 6
        # A torrent is named by `together.key`: its hash, and its instance
        # when several are on screen.
        self._torrents: dict[str, TorrentSnapshot] = {}
        self._views: dict[str, tuple[bool, ...]] = {}
        self._counts = [0] * len(VIEWS)
        self._trails: dict[str, Trails] = {}
        self._recorded: dict[str, StatusSnapshot] = {}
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
        #: The readings the states, the views and the order come from, by
        #: the name of their instance.
        self._readings: dict[str, TrackerReading | None] = {}
        #: What the order by space freed comes from, by the name of the
        #: instance.
        self._estimates: dict[str, FreedEstimate | None] = {}
        #: A reading arrived that the list does not follow yet.
        self._stale = False
        #: What an action would touch. A filter hides a selected torrent,
        #: it never drops it: the count says how many are not shown.
        self.selected: set[str] = set()
        #: The selection whose delete was last asked to be sized.
        self._sized_of: frozenset[str] = frozenset()
        self._sized: tuple[str, ...] = ()
        self._library: dict[str, TorrentSnapshot] = {}
        self._owners: dict[str, together.Member] = {}
        #: The connections the list comes from, and those the selection was
        #: made on, by the name of their instance.
        self._listed_of: dict[str, int] = {}
        self._selected_of: dict[str, tuple[int, int | None]] = {}
        #: The detail of the torrent under the cursor is on the right.
        self.opened = False
        self._detail: Detail | None = None
        #: With several instances on screen: the selection by instance, what
        #: each answered of it, and whether one is still to answer.
        self._parts: dict[str, tuple[str, ...]] = {}
        self._sizing = Sizing(self)
        self._owed = False

    @property
    def orders(self) -> tuple[Order, ...]:
        """Every order the list knows, as it stands."""
        return TOGETHER_ORDERS if self._grouped else ORDERS

    @property
    def _grouped(self) -> bool:
        """Whether the list is of every instance."""
        return together.shown(self.stage)

    def carry(self, previous: Page) -> None:
        assert isinstance(previous, TorrentsPage)
        self.order, self.reverse = previous.order, previous.reverse
        if self.order not in self.orders:
            # One instance alone has no order by instance.
            self.order = next(o for o in ORDERS if o.field == "category")
        self._view, self._text = previous._view, previous._text
        # The search is held by the controller, which is another one.
        self._search_at = self.stage.now

    # -- the list ------------------------------------------------------------

    def advance(self, dt: float) -> None:
        self._members = members = together.members(self.stage)
        statuses = tuple(member.state.status for member in members)
        new = any(statuses) and not _same(statuses, self._statuses)
        self._keep_to_one_instance(new)
        if new:
            self._statuses = statuses
            self._gather()
        readings = {
            member.name: member.state.trackers.current for member in members
        }
        if new or not _same(
            tuple(readings.values()), tuple(self._readings.values())
        ):
            self._readings, self._known = readings, None
            self._suggested = self._closest = None
            self._stale = True
        estimates = {member.name: _estimate_of(member) for member in members}
        if not _same(
            tuple(estimates.values()), tuple(self._estimates.values())
        ):
            self._stale = True
        self._estimates = estimates
        # A tab not shown costs no pass over the library.
        if self._stale and self.shown:
            self._stale = False
            self._sort_into_views()
            if self._query.filters:
                self._match()
            if any(self._statuses):
                self._arrange()
        if self.shown and self.stage.now >= self._search_at:
            self._search_at = float("inf")
            self._apply()
            self._listing.reset()
            self._arrange()
        if self.opened and self.shown:
            self._read_detail()
        self._owed = False
        if self._grouped and self.shown and self.selected:
            self._selection()
            self._owed = self._sizing.ask(self._parts)

    def wants_estimate(self) -> bool:
        return self.order.field == "freed"

    def _gather(self) -> None:
        """One list of the torrents of every instance on screen, and one
        more reading of the rates of those which listed again."""
        library, owners = {}, {}
        words = " ".join(self._query.words)
        for member in self._members:
            listed = member.controller.library
            for torrent in listed:
                key = together.key(member.name, torrent.hash)
                library[key], owners[key] = torrent, member
            status = member.state.status
            recorded = self._recorded.get(member.name)
            if status is not None and status is not recorded:
                self._recorded[member.name] = status
                self._trails.setdefault(member.name, Trails()).record(listed)
            # One which just joined holds the search of the others.
            if member.name and member.state.search != words:
                member.controller.set_search(words)
        self._library, self._owners = library, owners
        self._forget_gone()

    def _reading(self, key: str) -> TrackerReading | None:
        return self._readings.get(self._owners[key].name)

    def _condition(self, key: str) -> Condition:
        stats = self._owners[key].state.instance_stats
        return condition(
            self._torrents[key],
            self._reading(key),
            stats and stats.connection_status,
        )

    def _trail(self, key: str) -> Sequence[tuple[float, float]]:
        trails = self._trails.get(self._owners[key].name)
        return () if trails is None else trails.of(self._library[key].hash)

    def _unread_trackers(self) -> bool:
        return all(reading is None for reading in self._readings.values())

    def _sort_into_views(self) -> None:
        self._views = {
            key: views_of(one, self._reading(key))
            for key, one in self._library.items()
        }
        self._counts = [
            sum(shown[view] for shown in self._views.values())
            for view in range(len(VIEWS))
        ]

    def _apply(self) -> None:
        """Words go to the search of the state, filters are kept here."""
        self._match()
        for member in self._members:
            member.controller.set_search(" ".join(self._query.words))
        self._suggested = self._closest = None

    def _match(self) -> None:
        """What the filters keep of the library as it now is. The words
        need nothing: a refresh searches them again by itself."""
        query = self._parse(self._text.strip())
        self._query = query
        self._matching = None
        if query.filters:
            self._matching = frozenset(
                together.key(member.name, torrent_hash)
                for member in self._members
                for torrent_hash in member.controller.torrents_matching(query)
            )
        self._unread = 0
        if query.needs_trackers:
            for key, torrent in self._library.items():
                reading = self._reading(key)
                if reading is not None:
                    self._unread += torrent.hash not in reading.active

    def _parse(self, text: str) -> Query:
        return parse_query(
            text,
            known=self._values(),
            now=datetime.now().astimezone(),
            tracker_host=normalize_tracker_host,
        )

    def _values(self) -> Mapping[str, tuple[str, ...]]:
        if self._known is None:
            hosts = None
            if not self._unread_trackers():
                hosts = {
                    together.key(name, torrent_hash): found
                    for name, reading in self._readings.items()
                    if reading is not None
                    for torrent_hash, found in reading.hosts.items()
                }
            library = self._library.values()
            self._known = known_values(library, hosts)
        return self._known

    def _count_each(self, offered: Sequence[str]) -> list[int | None]:
        queries = [self._parse(token) for token in offered]
        unread = self._unread_trackers()
        each = [
            member.controller.torrents_counts(queries)
            for member in self._members
        ]
        return [
            (
                None
                if unread and query.needs_trackers
                else sum(counts[number] for counts in each)
            )
            for number, query in enumerate(queries)
        ]

    def _suggestions(self) -> tuple[Suggestion, ...]:
        if self._suggested is None:
            self._suggested = suggestions(
                self._text, offerable(self._values()), self._count_each
            )
        return self._suggested

    def _keep_to_one_instance(self, listed: bool) -> None:
        """A selection never follows to another instance, not even one
        that holds the same torrents. An instance which falls silent takes
        its own torrents out of it."""
        generation = {
            member.name: member.controller.connection_generation
            for member in self._members
        }
        if listed:
            self._listed_of = generation
        stamps = {
            name: (number, self._listed_of.get(name))
            for name, number in generation.items()
        }
        before, self._selected_of = self._selected_of, stamps
        # One instance alone is nameless: going to or from it changes all.
        if ("" in before) != ("" in stamps) or any(
            before[name] != stamps[name]
            for name in before.keys() & stamps.keys()
        ):
            self.selected.clear()
            self.opened, self._detail = False, None
        elif quiet := before.keys() - stamps.keys():
            self.selected.difference_update(
                [k for k in self.selected if together.split(k)[0] in quiet]
            )
            detail = self._detail
            if detail and together.split(detail.key)[0] in quiet:
                self.opened, self._detail = False, None

    def _read_detail(self) -> None:
        """Ask what the list does not hold, for the torrent the cursor is
        on. A read already under way is waited for, then this one asked."""
        current = self._listing.current
        if current is None or current not in self._owners:
            return
        if self._detail is None or self._detail.key != current:
            self._detail = Detail(current)
        detail = self._detail
        if not detail.due:
            return

        def done(answer: Any, error: Exception | None) -> None:
            detail.take(answer, error, self.stage.now)

        work = partial(
            self._owners[current].controller.collect_torrent_detail,
            self._library[current].hash,
        )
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
        moving = waits or owed or self._owed or self._flash()[1]
        return MOVING if moving else super().pace()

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
        keeps = self._matching
        # The same hash on two instances is two objects, each with its key.
        keys: dict[int, str] = {}
        found = []
        for member in self._members:
            visible_ = member.state.visible
            for torrent in visible_.matched if visible_ else ():
                key = together.key(member.name, torrent.hash)
                if self._views[key][self._view] and (
                    keeps is None or key in keeps
                ):
                    keys[id(torrent)] = key
                    found.append(torrent)

        def freed(torrent: TorrentSnapshot) -> int | None:
            estimate = self._estimates.get(self._owners[keys[id(torrent)]].name)
            return estimate and estimate.freed.get(torrent.hash.lower())

        torrents = arranged(
            found,
            self.order,
            reverse=self.reverse,
            reading=lambda torrent: self._reading(keys[id(torrent)]),
            instance=lambda torrent: self._owners[keys[id(torrent)]].name,
            freed=freed,
        )
        self._torrents = {keys[id(torrent)]: torrent for torrent in torrents}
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
        if query.needs_trackers and self._unread_trackers():
            said.append("! Trackers not read yet")
        if self._unread:
            many = "s" if self._unread > 1 else ""
            unread = f"{counted(self._unread)} torrent{many}"
            said.append(f"! Trackers unread: {unread}")
        if query.prefixed:
            said.append(f"Starts with: {' '.join(query.prefixed)}")
        return spelled("  ".join(said))

    @property
    def impossible(self) -> str:
        """The bounds that cross each other, empty when none do."""
        crossed = () if self._refused else self._query.impossible
        return (
            spelled(f"Impossible range: {' '.join(crossed)}") if crossed else ""
        )

    def values(self, key: str) -> Sequence[str]:
        return offerable(self._values()).get(key, ())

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
        if not any(self._statuses):
            return []
        listing = self._listing
        tiny = small(frame.width, frame.height)
        rows, rule = torrent_rows(frame.height, tiny=tiny)
        listing.fit(rows)
        current = listing.current
        # The detail takes the right of the page, the list what is left.
        large = frame.width
        if self.opened and current is not None:
            large -= 44 + (0 if tiny else min(24, (frame.width - 120) // 4))
        narrow = large < frame.width
        columns: _Columns | TorrentColumns = _Columns.of(frame.width)
        if tiny:
            columns = torrent_columns(large, self._instance_cells())
        # Beside the names, where the menu of actions opens.
        self._menu_left = columns.name + 6
        views = [
            View(title, count, alarms=title == "Needs you")
            for title, count in zip(VIEWS, self._counts, strict=True)
        ]
        zones = draw_views(
            frame,
            2,
            views,
            self._view,
            self._show_view,
            gap=view_gap(frame.width),
        )
        zones += self._draw_search(frame)
        if isinstance(columns, TorrentColumns):
            zones += self._press_titles(
                torrents_small.draw_titles(
                    frame, columns, self.order.field, self.reverse, large
                )
            )
        else:
            zones += self._draw_titles(frame, columns, narrow)
        words = self.stage.state.search.casefold().split()
        changed, glow = self._flash()
        for y, line in enumerate(listing.shown, start=_TOP):
            key = listing.keys[line]
            here = line == listing.cursor
            if here:
                draw_cursor(frame, y, large)
            if glow and key in changed:
                draw_flash(frame, y, large, glow)
            self._draw_torrent(
                frame, columns, y, key, here, words, narrow=narrow
            )
            if key in self.selected:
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
        draw_position(frame, listing, rule, large)
        self._draw_left_out(frame, rule, narrow)
        y = rule + 1
        if self.selected:
            self._draw_selection(frame, y, brief=tiny and narrow)
            y += 1
        if current is None:
            self._draw_nothing(frame)
            return zones + self._draw_suggestions(frame)
        torrent = self._torrents[current]
        self._draw_details(frame, y, current, large)
        if narrow:
            detail = self._detail
            if detail is None or detail.key != current:
                detail = Detail(current)
            trail = self._trail(current)
            draw = draw_small_detail if tiny else draw_detail
            draw(frame, large + 1, torrent, detail, trail, self.stage.now)
        return zones + self._draw_suggestions(frame)

    def _instance_cells(self) -> int:
        """The column of the instances of the small list, 0 for one alone."""
        if not self._grouped:
            return 0
        names = (width_of(spelled(one.name)) for one in self._members)
        return max(8, min(9, max(names, default=0)))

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

    def _draw_selection(self, frame: Frame, y: int, *, brief: bool) -> None:
        """What an action would touch, shown or not. `brief` says the count
        alone, a panel taking the rest of the line."""
        palette = frame.palette
        said = f"{counted(len(self.selected))} selected"
        x = frame.write(2, y, said, palette.text, bold=True)
        if brief:
            return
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
        # With several instances on screen, the page asks each itself.
        return () if self._grouped else self._selection()

    def _selection(self) -> tuple[str, ...]:
        if self.selected != self._sized_of:
            self._sized_of = frozenset(self.selected)
            self._sized = tuple(sorted(self._sized_of))
            self._parts = by_instance(self._sized)
        return self._sized

    def _freed(self) -> str | None:
        """What deleting the selection with its files frees, `None` while
        nothing read says it."""
        if self._grouped:
            self._selection()
            report = self._sizing.report(self._parts)[0]
        else:
            read = self.stage.state.freed.current
            if read is None or read[0] != self.wants_freed():
                return None
            report = read[1]
        return None if report is None else freed_words(report)

    def _draw_nothing(self, frame: Frame) -> None:
        palette = frame.palette
        if not self._counts[0]:
            frame.write(3, _TOP + 2, "No torrent yet", palette.soft)
            return
        if self.impossible:
            frame.write(3, _TOP + 2, self.impossible, palette.warning)
        else:
            x = frame.write(3, _TOP + 2, "Nothing matches.", palette.soft)
            if self._closest is None:
                library = self._library.values()
                self._closest = closest_word(self._query.words, library)
            if self._closest:
                x = frame.write(x + 1, _TOP + 2, "Did you mean", palette.faint)
                frame.write(x + 1, _TOP + 2, f"{spelled(self._closest)}?")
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
        hidden = "" if order in (*_COLUMNS, "instance") else order
        flow = self.order.label if hidden else "Flow"
        where = "instance" if self._grouped else "category"
        # The last columns touch: the arrow of one needs room on its left.
        last = 2 if order == where else 0
        ratio_end = columns.ratio_end - (2 if order == "seeds" else last)
        for title, x, ends, field in (
            ("Name", 3, False, "name"),
            ("Size", columns.size_end, True, "size"),
            ("State", columns.state, False, "activity"),
            (flow, columns.flow, False, hidden),
            ("Ratio", ratio_end, True, "ratio"),
            ("Seeds", columns.seeds_end - last, True, "seeds"),
            (where.title(), columns.category - last, False, where),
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

    def _press_titles(self, found: list[tuple[int, int, str]]) -> list[Zone]:
        return [
            Zone(x, 4, end, 5, lambda field=field: self._press_title(field))
            for x, end, field in found
        ]

    def _press_title(self, field: str) -> None:
        """Pressing the title of the order in force turns it around."""
        order = next(one for one in self.orders if one.field == field)
        self.sort_by(order, reverse=order is self.order and not self.reverse)

    def _draw_torrent(
        self,
        frame: Frame,
        columns: _Columns | TorrentColumns,
        y: int,
        key: str,
        here: bool,
        words: Sequence[str],
        *,
        narrow: bool,
    ) -> None:
        torrent = self._torrents[key]
        palette, state = frame.palette, self._condition(key)
        faint = palette.soft if here else palette.faint
        # A tracker's trouble is said in the state: it lights nothing else.
        lively = condition(torrent).mood is not Mood.QUIET
        ink = palette.text if lively or here else palette.soft
        if words:
            ink = palette.soft
        name = clipped(torrent_name(torrent.name), columns.name)
        frame.write(3, y, name, ink, bold=here)
        for word in words:
            at = name.casefold().find(word)
            if at >= 0:
                start = 3 + width_of(name[:at])
                found = name[at : at + len(word)]
                frame.write(start, y, found, palette.text, bold=True)
        if isinstance(columns, TorrentColumns):
            torrents_small.draw_cells(
                frame,
                y,
                columns,
                torrent,
                state,
                here=here,
                order=self.order.field,
                owner=spelled(self._owners[key].name),
                estimate=self._estimates.get(self._owners[key].name),
            )
            return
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
        self._draw_flow(frame, columns, y, key, faint)
        ink = palette.soft if lively else faint
        frame.write_right(columns.ratio_end, y, f"{torrent.ratio:.2f}", ink)
        seeds = torrent.swarm_seeds
        said = "?" if seeds is None else counted(seeds)
        ink = palette.warning if state.word == "No seeds" else faint
        frame.write_right(columns.seeds_end, y, said, ink)
        room = columns.width - columns.category
        where = self._owners[key].name
        if where:
            # A name cut short stays off the edge of the screen.
            where, room = spelled(where), room - 1
        else:
            where = torrent_name(torrent.category)
        frame.write(columns.category, y, clipped(where, room), faint)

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
            frame.write_right(x + 14, y, format_percentage(torrent.progress))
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
        key: str,
        faint: Colour,
    ) -> None:
        torrent = self._torrents[key]
        if self.order.field in _HIDDEN:
            said = hidden_measure(
                torrent,
                self.order.field,
                datetime.now().astimezone(),
                self._estimates.get(self._owners[key].name),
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
            self._trail(key),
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

    def _draw_details(self, frame: Frame, y: int, key: str, large: int) -> None:
        """The torrent under the cursor, and why it is where it is."""
        torrent, reading = self._torrents[key], self._reading(key)
        palette, state = frame.palette, self._condition(key)
        narrow = large < frame.width
        room = large - 4 if narrow else frame.width * 3 // 5
        added = since(torrent.added_at, datetime.now().astimezone())
        hosts = reading and reading.hosts.get(torrent.hash)
        where = self._owners[key].name
        facts = [
            ", ".join(map(tracker_host, hosts or ())),
            spelled(torrent.save_path or ""),
            f"added {added}" if torrent.added_at else "",
            f"on {spelled(where)}" if where else "",
            *map(torrent_name, sorted(torrent.tags)),
        ]
        if small(frame.width, frame.height):
            torrents_small.draw_about(
                frame,
                y,
                large,
                torrent,
                state,
                [*filter(None, facts)],
                bold=not self.selected,
            )
            return
        frame.write(
            2,
            y,
            clipped(torrent_name(torrent.name), room),
            bold=not self.selected,
        )
        ink = {Mood.WARNING: palette.warning, Mood.ERROR: palette.error}.get(
            state.mood, palette.soft
        )
        frame.write(2, y + 1, clipped(state.why, room), ink)
        if narrow:
            return
        said = clipped("   ".join(filter(None, facts)), room)
        frame.write(2, y + 2, said, palette.faint)
        trail = self._trail(key)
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

    def _search_place(self, frame: Frame) -> tuple[int, int, int]:
        """Where the search stands: beside the views, or in a small window
        on a line of its own."""
        if small(frame.width, frame.height):
            return 2, 3, frame.width - 4
        return frame.width - 2 - _SEARCH_WIDTH, 2, _SEARCH_WIDTH

    def _draw_search(self, frame: Frame) -> list[Zone]:
        palette, text = frame.palette, self._text
        x, y, width = self._search_place(frame)
        active = self.typing or bool(text)
        frame.paint(
            x,
            y,
            width,
            palette.cursor if self.typing else palette.panel,
        )
        ink = palette.text if active else palette.faint
        frame.write(x + 1, y, "/", ink, bold=active)
        zones = [Zone(x, y, x + width, y + 1, self._start_typing)]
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
        room = width - 6 - width_of(found)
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
        frame.write_right(x + width - 1, y, found, ink)
        return zones

    def _draw_suggestions(self, frame: Frame) -> list[Zone]:
        found = self._suggestions() if self.typing else ()
        if not found:
            return []
        palette = frame.palette
        x, y, width = self._search_place(frame)
        y, width = y + 1, min(width, 44)
        draw_box(frame, x, y, width, len(found), palette.border)
        zones = []
        for number, one in enumerate(found):
            row, here = y + 1 + number, number == 0
            if here:
                highlight(frame, x + 1, row, width - 2)
            ink = palette.text if here else palette.soft
            said = clipped(torrent_name(one.shown), width // 2)
            frame.write(x + 3, row, said, ink, bold=here)
            ink = palette.soft if here else palette.faint
            note = clipped(one.note, width // 2 - 6)
            frame.write_right(x + width - 3, row, note, ink)
            press = partial(self._complete, one)
            zones.append(Zone(x, row, x + width, row + 1, press))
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
        acts = []
        if current or self.selected:
            acts = [Hint("a", "Actions")]
        end = (None, Hint("?", "Help"))
        way = self._way_back()
        back = [] if way is None else [Hint("esc", way[0])]
        hashes = Hint("h", copies)
        if self.opened and current:
            read = Hint("r", "Read Again")
            return (move, views, *back, None, read, hashes, *acts, *end)
        if self.selected:
            return (move, views, *back, None, *select, *acts, hashes, *end)
        away = bool(self._text or self._view)
        return (
            move,
            Hint("←→", "Sort"),
            views,
            *details,
            *back,
            None,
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
        elif key == "r" and self._listing.current is not None:
            self._read_again(self._listing.current)
        elif key in ("h", "a"):
            (self._copy_hashes if key == "h" else self._open_actions)()
        elif key == "escape":
            way = self._way_back()
            if way is not None:
                way[1]()
        else:
            return self._listing.press_key(key)
        return True

    def _read_again(self, current: str) -> None:
        """The detail when open, else the list."""
        if self.opened and self._detail is not None:
            self._detail.due, self._detail.read_at = True, None
            self.advance(0)
        else:
            self._reread = frozenset({current}), self.stage.now
            self.stage.refresh()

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
        keys = self.aimed()
        unshown = frozenset(key for key in keys if key not in self._torrents)
        torrents = tuple(self._library[key] for key in keys)
        forget = self.selected.difference_update
        owners = ()
        if self._grouped:
            owners = tuple(self._owners[key] for key in keys)
        return Target(torrents, unshown, forget, self._rows_of, owners)

    def _rows_of(self, keys: Collection[str]) -> set[int]:
        """The lines of the screen the torrents of `keys` are on."""
        listing = self._listing
        return {
            _TOP + line - listing.first
            for line in listing.shown
            if listing.keys[line] in keys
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
        columns = _COLUMNS
        if self._grouped:
            columns = (*_COLUMNS[:-1], "instance")
        field = self.order.field
        here = columns.index(field) if field in columns else 2
        field = columns[(here + step) % len(columns)]
        self.sort_by(next(one for one in self.orders if one.field == field))


def _same(these: Sequence[object], those: Sequence[object]) -> bool:
    """The very same readings, in the same order."""
    return len(these) == len(those) and all(map(is_, these, those))


#: An estimate which sizes nothing: every line says "unknown".
_UNSIZED = FreedEstimate({})


def _estimate_of(member: together.Member) -> FreedEstimate | None:
    """What was read of the space `member` would free, `None` while it is
    still to be read."""
    reading = member.state.estimate
    # One of several, which has a name, may never be read: it says so.
    silent = reading.value is None and not member.answering
    if member.name and (reading.failure or silent):
        return _UNSIZED
    return reading.current

"""The category and the tags of some torrents: chosen among the ones
qBittorrent has, or typed to be made."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from qbit_core.qbit.client import failure_motif
from qbit_core.shared.selection import normalize_tags
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    torrent_name,
    width_of,
)
from qbit_ops.tui.canvas.pages.history_data import Said
from qbit_ops.tui.canvas.sheet import Field, TextField
from qbit_ops.tui.canvas.stage import Stage, reason
from qbit_ops.tui.canvas.typed import typed
from qbit_ops.tui.canvas.window import capped
from qbit_ops.tui.canvas.windows.change import (
    ChangeSheet,
    Parts,
    Rank,
    Ranked,
    Target,
    done,
    missed,
    named,
    ranked,
)
from qbit_ops.tui.mutations import ActionOutcome, TorrentRequest

#: Rows of a list on screen; the others are reached with the arrows.
_ROWS = 10
#: Rows it keeps however long the notes are.
_FEWEST = 3
#: The categories and the tags of an instance.
_Lists = tuple[tuple[str, ...], tuple[str, ...]]


class _Waiting(Field):
    """What stands for the list while it is not there."""

    def press_key(self, key: str) -> None:
        """No value to change."""


class _New(TextField):
    """The name of one which is not listed, typed under the list."""

    def __init__(self, placeholder: str) -> None:
        super().__init__(placeholder=placeholder)
        self.chosen = False

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        palette = frame.palette
        ticked = self.chosen and self.value.strip()
        sign, ink = ("✓", palette.text) if ticked else ("+", palette.faint)
        frame.write(x, y, sign, ink, bold=True)
        super().draw(frame, x + 3, y, width - 3, here=here)


class _Option(Field):
    """One choice of a list. Under the cursor, it is the one chosen."""

    def __init__(self, name: str, label: str, count: str) -> None:
        super().__init__(label)
        self.name = name
        self.chosen = False
        self.count = count

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        palette = frame.palette
        if self.chosen:
            frame.write(x, y, "✓", palette.text, bold=True)
        ink = palette.text if self.chosen else palette.soft
        room = width - width_of(self.count) - 6
        label = clipped(torrent_name(self.label), room)
        frame.write(x + 3, y, label, ink, bold=self.chosen)
        faint = palette.soft if here else palette.faint
        frame.write_right(x + width, y, self.count, faint)

    def press_key(self, key: str) -> None:
        """Chosen by the cursor, not by a key."""


class _Tag(Field):
    """A tag on, off, or on only some of the torrents."""

    hint = Hint("space", "Turn On or Off")

    def __init__(self, name: str, on: int, of: int) -> None:
        super().__init__(name)
        self.name = name
        self.initial = True if on == of else None if on else False
        self.on = self.initial
        #: Whether the tag is among those typed, which adds it.
        self.typed = False
        self.count = f"on {counted(on)} of {counted(of)}"

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        palette, end = frame.palette, x + width
        on = self.typed or self.on
        ink = palette.text if here or on else palette.soft
        # The count of a tag some carried stays once it is switched.
        note = self.count if self.initial is None else ""
        room = width - width_of(note) - 8
        label = clipped(torrent_name(self.name), room)
        frame.write(x, y, label, ink, bold=here)
        frame.write(end - 4, y, "━━━━", palette.ok if on else palette.faint)
        knob = {True: end - 1, None: end - 3, False: end - 4}[on]
        frame.write(knob, y, "●", palette.ok if on else palette.soft)
        faint = palette.soft if here else palette.faint
        frame.write_right(end - 6, y, note, faint)

    def press_key(self, key: str) -> None:
        if key == "space":
            self.on = not self.on
        elif key in ("left", "right"):
            self.on = key == "right"

    def click(self) -> None:
        self.on = not self.on


class _ListSheet(ChangeSheet):
    """A sheet of one list, read from qBittorrent once open, and of a new
    name typed under it."""

    reading = ""
    naming = ""

    def __init__(self, stage: Stage, target: Target) -> None:
        super().__init__(stage, target, [[_Waiting(self.reading)]])
        #: Listed last, once the list is read.
        self._new = _New(self.naming)
        self._listed = False
        self._asking = False
        #: Why there is no list, and the client which listed the page then.
        self._unlisted: Said | None = None
        self._listing: object = None
        #: The first row shown, and whether the pointer chose the cursor.
        self._first = 0
        self._pointed = False
        #: The height of the screen, and the line the list was put at on it.
        self._placed: tuple[int, int] | None = None
        #: The lines kept below a list cut short for what it does not show.
        self._kept = 0

    def kept_lines(self) -> int:
        """The lines the notes may need once part of the list is off."""
        return 0

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Once listed, the window stays put as its notes grow, for a second
        click to land where the first did."""
        x, y = super().place(frame, width, height)
        if self._placed and self._placed[0] == frame.height:
            y = max(1, min(self._placed[1], frame.height - 3 - height))
        if self._listed:
            self._placed = (frame.height, y)
        return x, y

    def press_key(self, key: str) -> bool:
        self._pointed = False
        return super().press_key(key)

    def _press_field(self, field: Field) -> None:
        super()._press_field(field)
        self._pointed = True

    def offered(
        self, categories: Sequence[str], tags: Sequence[str]
    ) -> list[Field]:
        """The rows of the list."""
        raise NotImplementedError

    @property
    def action(self) -> str:
        return "Try Again" if self._unlisted else super().action

    def ready(self) -> bool:
        if self._unlisted:
            return not self.change.lost
        return super().ready()

    def confirm(self) -> None:
        if self._unlisted:
            self._unlisted = None
        else:
            super().confirm()

    def advance(self) -> None:
        if self._listed:
            super().advance()
            return
        listing = self.change.listed()
        if self._unlisted and listing != self._listing:
            self._unlisted = None
        if not (self._asking or self._unlisted):
            if self.change.lost:
                self.change.advance()
                return
            self._listing, self.field.label = listing, self.reading
            self._asking = True
            if not self.stage.run(self._read_lists(), self._take_lists):
                self._asking = False

    def _read_lists(self) -> Callable[[], _Lists | Said]:
        """What reads the lists of the instances of the torrents: the
        categories they all have, as choosing one makes none, and every
        tag."""
        shares = self.target.shares
        if not shares:
            return self.stage.controller.collect_instance_lists
        members = [member for member, _ in shares]

        def read() -> _Lists | Said:
            found: list[_Lists] = []
            for member in members:
                try:
                    found.append(member.controller.collect_instance_lists())
                except Exception as error:
                    return missed(spelled(member.name), failure_motif(error))
            categories = set.intersection(*(set(c) for c, _ in found))
            tags = dict.fromkeys(tag for _, listed in found for tag in listed)
            first = found[0][0]
            return tuple(c for c in first if c in categories), tuple(tags)

        return read

    def _take_lists(
        self, lists: _Lists | Said | None, error: Exception | None
    ) -> None:
        self._asking = False
        if error is not None or lists is None or isinstance(lists, Said):
            said = lists if isinstance(lists, Said) else None
            if error is not None:
                said = Said(f"Not read: {reason(error)}", True)
            self._unlisted = said
            self.field.label = "Nothing to choose from."
            return
        self._listed = True
        fields = [*self.offered(*lists), self._new]
        self.groups = [fields]
        self.fields = fields
        self.field = next(
            (f for f in fields if isinstance(f, _Option) and f.chosen),
            fields[0],
        )

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        """Draws the rows around the cursor when the list is long, or when
        the notes need its lines. The row of a new name stays under them."""
        entries = [one for one in self.fields if one is not self._new]
        pinned = self.fields[len(entries) :]
        at = min(self.fields.index(self.field), max(len(entries) - 1, 0))
        self._cut = False
        said = sum(
            len(capped(note.text, self.note_width + note.past, 6))
            for note in self.remarks()
        )
        # Eleven lines go to the title, the box, the buttons and the footer.
        room = frame.height - 11 - len(pinned) - said
        if self._placed and self._placed[0] == frame.height:
            # Below the line it stands at, the list gives way to the notes.
            below = frame.height - 10 - len(pinned) - self._placed[1] - said
            room = min(room, below)
        rows = max(_FEWEST, min(_ROWS, room))
        self._cut = len(entries) > rows
        self._kept = self.kept_lines() if self._cut else 0
        if self._cut:
            # One line says where the cursor stands.
            rows = max(_FEWEST, min(_ROWS, room - 1 - self._kept))
        # The arrows centre the list; under the pointer it stays where it is.
        first = self._first if self._pointed else at - rows // 2
        first = max(at - rows + 1, min(first, at))
        self._first = max(0, min(first, len(entries) - rows))
        self.groups = [[*entries[self._first : self._first + rows], *pinned]]
        return super().body(frame, x, y, width)

    def remarks(self) -> Sequence[Ranked]:
        said = list(super().remarks())
        if self._unlisted:
            palette, width = self.stage.palette, self.note_width
            past = self.note_past
            said[0:0] = ranked([self._unlisted], palette, width, past)
        if self._cut:
            listed = len(self.fields) - 1
            at = min(self.fields.index(self.field) + 1, listed)
            position = f"{counted(at)} of {counted(listed)}"
            faint = self.stage.palette.faint
            said.insert(0, Ranked(Rank.STANDS, position, faint))
        return said


class CategoryWindow(_ListSheet):
    heading = "Category"
    reading = "Reading the categories…"
    naming = "New category…"
    #: Those of the folder which moves.
    lines_for_one = 2

    def __init__(self, stage: Stage, target: Target) -> None:
        super().__init__(stage, target)
        common = {torrent.category for torrent in target.torrents}
        #: The category all of them have, `None` when they differ.
        self._common = common.pop() if len(common) == 1 else None

    def offered(
        self, categories: Sequence[str], tags: Sequence[str]
    ) -> list[Field]:
        counts: dict[str, int] = {}
        for member in together.members(self.stage):
            for torrent in member.controller.library:
                counts[torrent.category] = counts.get(torrent.category, 0) + 1
        rows: list[Field] = []
        for name in (*categories, ""):
            count = counted(counts.get(name, 0))
            row = _Option(name, name or "None", count)
            row.chosen = name == self._common
            rows.append(row)
        return rows

    def press_key(self, key: str) -> bool:
        before = self.field
        super().press_key(key)
        if self.field is not before or key == "space":
            self._choose(self.field)
        return True

    def _press_field(self, field: Field) -> None:
        super()._press_field(field)
        if not self.frozen:
            self._choose(field)

    def _choose(self, chosen: Field) -> None:
        if isinstance(chosen, _Option | _New) and not self.frozen:
            for row in self.fields:
                if isinstance(row, _Option | _New):
                    row.chosen = row is chosen

    def requests(self) -> Sequence[TorrentRequest]:
        for row in self.fields:
            if isinstance(row, _Option | _New) and row.chosen:
                new = isinstance(row, _New)
                name = row.value.strip() if new else row.name
                # Nothing typed is not a wish for no category.
                if name == self._common or (new and not name):
                    return ()
                hashes = self.target.hashes
                if not name:
                    return (TorrentRequest("category_clear", hashes),)
                return (
                    TorrentRequest(
                        "category_set",
                        hashes,
                        category=name,
                        create_category=new,
                    ),
                )
        return ()

    def remarks(self) -> Sequence[Ranked]:
        said = list(super().remarks())
        if creation := self._creation():
            moving = (Rank.MOVES, Rank.SWITCHES)
            at = next(
                (n for n, one in enumerate(said) if one.rank in moving),
                len(said),
            )
            ink = self.stage.palette.text
            said.insert(at, Ranked(Rank.STANDS, creation, ink))
        return said

    def _creation(self) -> str:
        """What the preview says of the category it would make, and where
        among several instances."""
        shown = self.change.shown
        if shown is None:
            return ""
        made = [plan for plan in shown.plans if plan.category_needs_creation]
        if not made:
            return ""
        name = clipped(typed(made[0].category or ""), 30)
        said = f"Creates the category {name}"
        if isinstance(shown, Parts):
            on = [
                clipped(spelled(part.member.name), 20)
                for part in shown.parts
                if part.fresh is not None
                and any(p.category_needs_creation for p in part.fresh.plans)
            ]
            few = len(on) < 3
            where = " and ".join(on) if few else f"{counted(len(on))} instances"
            said = f"{said} on {where}"
        return f"{said}."

    def said(self, outcome: ActionOutcome) -> str:
        (plan,) = outcome.sent
        if plan.category:
            category = clipped(typed(plan.category), 30)
            return f"{done(plan)} to {category}"
        return f"Removed the category of {named(plan.changes)}"


class TagsWindow(_ListSheet):
    heading = "Tags"
    reading = "Reading the tags…"
    naming = "New tags, separated by commas"
    #: The lines which name the tags sent, in the image being drawn.
    _named = 0

    def offered(
        self, categories: Sequence[str], tags: Sequence[str]
    ) -> list[Field]:
        torrents = self.target.torrents
        carried: dict[str, int] = {}
        for torrent in torrents:
            for tag in torrent.tags:
                carried[tag] = carried.get(tag, 0) + 1
        return [_Tag(tag, carried.get(tag, 0), len(torrents)) for tag in tags]

    def _typed(self) -> tuple[str, ...]:
        return normalize_tags((self._new.value,))

    def _unlisted_tags(self) -> list[str]:
        """The tags typed which qBittorrent does not have yet."""
        listed = {row.name for row in self.fields if isinstance(row, _Tag)}
        return [name for name in self._typed() if name not in listed]

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        wanted = set(self._typed())
        for row in self.fields:
            if isinstance(row, _Tag):
                row.typed = row.name in wanted
        return super().body(frame, x, y, width)

    def requests(self) -> Sequence[TorrentRequest]:
        rows = [row for row in self.fields if isinstance(row, _Tag)]
        wanted = set(self._typed())
        added = (
            *(
                row.name
                for row in rows
                if (row.on or row.name in wanted) and row.initial is not True
            ),
            *self._unlisted_tags(),
        )
        removed = tuple(
            row.name
            for row in rows
            if row.on is False
            and row.initial is not False
            and row.name not in wanted
        )
        hashes = self.target.hashes
        asked: list[TorrentRequest] = []
        if added:
            asked.append(TorrentRequest("tag_add", hashes, tags=added))
        if removed:
            asked.append(TorrentRequest("tag_remove", hashes, tags=removed))
        return tuple(asked)

    def kept_lines(self) -> int:
        return len(self.requests())

    def remarks(self) -> Sequence[Ranked]:
        """A tag switched may have left the screen: the tags sent are then
        named, those first, before anything is sent."""
        said = list(super().remarks())
        self._named = 0
        ink = self.stage.palette.text
        new = self._unlisted_tags()
        if new:
            verb = "Creates the tag" if len(new) == 1 else "Creates the tags"
            line = self._named_tags(verb, [typed(name) for name in new])
            said.insert(int(self._cut), Ranked(Rank.STANDS, line, ink))
        if not self._cut:
            return said
        seen = {row.name for row in self.groups[0] if isinstance(row, _Tag)}
        # A new one is named by its own line.
        requests = [
            (asked.action, [tag for tag in asked.tags if tag not in new])
            for asked in self.requests()
        ]
        if all(tag in seen for _, tags in requests for tag in tags):
            return said
        parts = [
            self._named_tags(
                "Adds" if action == "tag_add" else "Removes",
                sorted(tags, key=seen.__contains__),
            )
            for action, tags in requests
            if tags
        ]
        if width_of(" ".join(parts)) <= self.note_width:
            parts = [" ".join(parts)]
        self._named = len(parts)
        said[1:1] = [Ranked(Rank.STANDS, part, ink) for part in parts]
        return said

    def _draw_notes(self, frame: Frame, x: int, y: int) -> int:
        """The lines kept and not used stay blank, for the buttons not to
        move under the pointer as the list does."""
        end = super()._draw_notes(frame, x, y)
        blank = self._kept - self._named
        self._silent = max(0, self._silent - blank)
        return end + blank

    def _named_tags(self, verb: str, tags: Sequence[str]) -> str:
        """`verb` and as many of `tags` as one line holds, the others
        counted."""
        width = self.note_width - 1
        said = ""
        for number, tag in enumerate(tags, start=1):
            name = torrent_name(tag)
            more = len(tags) - number
            rest = f" and {counted(more)} more" if more else ""
            longer = f"{said}, {name}" if said else f"{verb} {name}"
            if width_of(longer + rest) > width:
                if said:
                    return f"{said} and {counted(more + 1)} more."
                room = width - width_of(f"{verb} {rest}")
                return f"{verb} {clipped(name, room)}{rest}."
            said = longer
        return f"{said}."

    def said(self, outcome: ActionOutcome) -> str:
        changed = {c.hash: c for plan in outcome.sent for c in plan.changes}
        return f"Tags set on {named(tuple(changed.values()))}"

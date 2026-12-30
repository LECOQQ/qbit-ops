"""The category and the tags of some torrents, chosen among the ones
qBittorrent has."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from qbit_core.qbit.client import failure_motif
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled, width_of
from qbit_ops.tui.canvas.pages.history_data import Said
from qbit_ops.tui.canvas.sheet import Field
from qbit_ops.tui.canvas.stage import Stage, reason
from qbit_ops.tui.canvas.window import capped
from qbit_ops.tui.canvas.windows.change import (
    ChangeSheet,
    Rank,
    Ranked,
    Target,
    done,
    missed,
    named,
    ranked,
)
from qbit_ops.tui.state import ActionOutcome, TorrentRequest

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
        label = clipped(spelled(self.label), room)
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
        self.count = f"on {counted(on)} of {counted(of)}"

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        palette, end = frame.palette, x + width
        ink = palette.text if here or self.on else palette.soft
        # The count of a tag some carried stays once it is switched.
        note = self.count if self.initial is None else ""
        room = width - width_of(note) - 8
        label = clipped(spelled(self.name), room)
        frame.write(x, y, label, ink, bold=here)
        frame.write(
            end - 4, y, "━━━━", palette.ok if self.on else palette.faint
        )
        knob = {True: end - 1, None: end - 3, False: end - 4}[self.on]
        frame.write(knob, y, "●", palette.ok if self.on else palette.soft)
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
    """A sheet of one list, read from qBittorrent once open."""

    reading = ""
    empty = ""

    def __init__(self, stage: Stage, target: Target) -> None:
        super().__init__(stage, target, [[_Waiting(self.reading)]])
        self._listed = False
        self._asking = False
        #: Why there is no list.
        self._unlisted: Said | None = None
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

    def advance(self) -> None:
        if self._listed:
            super().advance()
        elif not (self._asking or self._unlisted):
            if self.change.lost:
                self.change.advance()
                return
            self._asking = self.stage.run(self._read_lists(), self._take_lists)

    def _read_lists(self) -> Callable[[], _Lists | Said]:
        """What reads the lists of the instances of the torrents: the
        categories they all have, as no category is made, and every tag."""
        shares = self.target.shares()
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
        fields = self.offered(*lists) or [_Waiting(self.empty)]
        self.groups = [fields]
        self.fields = fields
        self.field = next(
            (f for f in fields if isinstance(f, _Option) and f.chosen),
            fields[0],
        )

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        """Draws the rows around the cursor when the list is long, or when
        the notes need its lines."""
        at = self.fields.index(self.field)
        self._cut = False
        said = sum(
            len(capped(note.text, self.note_width + note.past, 6))
            for note in self.remarks()
        )
        # Eleven lines go to the title, the box, the buttons and the footer.
        room = frame.height - 11 - said
        if self._placed and self._placed[0] == frame.height:
            # Below the line it stands at, the list gives way to the notes.
            room = min(room, frame.height - 10 - self._placed[1] - said)
        rows = max(_FEWEST, min(_ROWS, room))
        self._cut = len(self.fields) > rows
        self._kept = self.kept_lines() if self._cut else 0
        if self._cut:
            # One line says where the cursor stands.
            rows = max(_FEWEST, min(_ROWS, room - 1 - self._kept))
        # The arrows centre the list; under the pointer it stays where it is.
        first = self._first if self._pointed else at - rows // 2
        first = max(at - rows + 1, min(first, at))
        self._first = max(0, min(first, len(self.fields) - rows))
        self.groups = [self.fields[self._first : self._first + rows]]
        return super().body(frame, x, y, width)

    def remarks(self) -> Sequence[Ranked]:
        said = list(super().remarks())
        if self._unlisted:
            palette, width = self.stage.palette, self.note_width
            past = self.note_past
            said[0:0] = ranked([self._unlisted], palette, width, past)
        if self._cut:
            at = self.fields.index(self.field) + 1
            position = f"{counted(at)} of {counted(len(self.fields))}"
            faint = self.stage.palette.faint
            said.insert(0, Ranked(Rank.STANDS, position, faint))
        return said


class CategoryWindow(_ListSheet):
    heading = "Category"
    reading = "Reading the categories…"
    empty = "No category."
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
        if isinstance(chosen, _Option) and not self.frozen:
            for row in self.fields:
                if isinstance(row, _Option):
                    row.chosen = row is chosen

    def requests(self) -> Sequence[TorrentRequest]:
        for row in self.fields:
            if isinstance(row, _Option) and row.chosen:
                if row.name == self._common:
                    return ()
                hashes = self.target.hashes
                if not row.name:
                    return (TorrentRequest("category_clear", hashes),)
                return (
                    TorrentRequest("category_set", hashes, category=row.name),
                )
        return ()

    def said(self, outcome: ActionOutcome) -> str:
        (plan,) = outcome.sent
        if plan.category:
            category = clipped(spelled(plan.category), 30)
            return f"{done(plan)} to {category}"
        return f"Removed the category of {named(plan.changes)}"


class TagsWindow(_ListSheet):
    heading = "Tags"
    reading = "Reading the tags…"
    empty = "No tag yet."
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

    def requests(self) -> Sequence[TorrentRequest]:
        rows = [row for row in self.fields if isinstance(row, _Tag)]
        added = tuple(
            row.name for row in rows if row.on and row.initial is not True
        )
        removed = tuple(
            row.name
            for row in rows
            if row.on is False and row.initial is not False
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
        if not self._cut:
            return said
        seen = {row.name for row in self.groups[0] if isinstance(row, _Tag)}
        requests = self.requests()
        if all(tag in seen for asked in requests for tag in asked.tags):
            return said
        parts = [
            self._named_tags(
                "Adds" if asked.action == "tag_add" else "Removes",
                sorted(asked.tags, key=seen.__contains__),
            )
            for asked in requests
        ]
        if width_of(" ".join(parts)) <= self.note_width:
            parts = [" ".join(parts)]
        self._named = len(parts)
        ink = self.stage.palette.text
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
            name = spelled(tag)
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

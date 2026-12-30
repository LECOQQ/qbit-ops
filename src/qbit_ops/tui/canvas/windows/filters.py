"""The filters of the torrent list: a sheet that writes the search text.

It holds nothing of its own: it reads the text when it opens, and each
change is written back to it in the grammar of the search.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, ClassVar, NamedTuple

from qbit_core.shared.query import (
    STATES,
    UNREGISTERED,
    quoted,
    split_values,
    tokens,
    unquoted,
    written,
)
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import across
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, tail_of, width_of
from qbit_ops.tui.canvas.pages.torrents_data import host_only
from qbit_ops.tui.canvas.sheet import (
    ChoiceField,
    Field,
    Note,
    SheetWindow,
    SwitchField,
    TextField,
)
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.typed import typed

if TYPE_CHECKING:
    from qbit_ops.tui.canvas.pages.torrents import TorrentsPage

#: The digits of an AZERTY keyboard, without shift.
_AZERTY_DIGITS = str.maketrans(
    "&é\"'(-è_çà",  # ai-hygiene: allow-french-in-src
    "1234567890",
)
#: What a field of values says while it holds none.
_ANY = "any"
#: The longest figure a bound takes, its unit included.
_LONGEST_FIGURE = 8
#: The lines of the longest section: the sheet keeps them.
_LINES = 7

_AT_LEAST = ((">", "at least"), ("<", "at most"))
_SINCE = (("<", "in the last"), (">", "before"))
_AGE = "Like 12h, 7d or 6w"
_SIZE = "Like 500MiB, 10GiB or 1.5TiB"
_HELP = {
    "category": "Several: films, audio",
    "tag": "Several: keep, rare",
    "state": "Several: seeding, stalled",
    "pattern": "Like S0[1-3]",
    "size": _SIZE,
    "sent": _SIZE,
    "wasted": _SIZE,
    "ratio": "Like 1.5",
    "progress": "A percentage, like 95",
    "added": _AGE,
    "finished": _AGE,
    "active": _AGE,
    "seeding": _AGE,
}


class _Line(NamedTuple):
    """One field of the sheet, and what it writes: `key:value`."""

    label: str
    key: str
    kind: str = "list"
    sides: tuple[tuple[str, str], ...] = _AT_LEAST


_SECTIONS = (
    (
        "Place",
        (
            _Line("Category", "category"),
            _Line("Except Category", "-category"),
            _Line("Tags, Any Of", "tag"),
            _Line("Tags, All Of", "tag+"),
            _Line("Except Tags", "-tag"),
            _Line("Folder", "folder"),
            _Line("Except Folder", "-folder"),
        ),
    ),
    (
        "Name and State",
        (
            _Line("Name Contains", "", "text"),
            _Line("Name Without", "-name", "text"),
            _Line("Name Pattern", "pattern", "text"),
            _Line("State", "state"),
            _Line("Except State", "-state"),
            _Line("Finished", "done", "yes"),
            _Line("Private", "private", "yes"),
        ),
    ),
    (
        "Size and Ratio",
        (
            _Line("Size", "size", "range"),
            _Line("Ratio", "ratio", "range"),
            _Line("Seeds", "seeds", "range"),
            _Line("Progress", "progress", "range"),
            _Line("Sent", "sent", "range"),
            _Line("Wasted", "wasted", "range", _AT_LEAST[:1]),
        ),
    ),
    (
        "Dates",
        (
            _Line("Added", "added", "range", _SINCE),
            _Line("Finished", "finished", "range", _SINCE),
            _Line("Last Active", "active", "range", _SINCE),
            _Line("Seeding For", "seeding", "range", _AT_LEAST[:1]),
        ),
    ),
    (
        "Trackers",
        (
            _Line("Tracker", "tracker"),
            _Line("Except Tracker", "-tracker"),
            _Line("Without a Tracker", "tracker:none", "switch"),
            _Line("No Longer Registered", f"state:{UNREGISTERED}", "switch"),
        ),
    ),
)


class _Words(TextField):
    """A value typed, or one of those the library has, `←` `→`."""

    hint = Hint("type", "Its Text")

    def __init__(self, line: _Line, choices: Sequence[str]) -> None:
        super().__init__(line.label, placeholder=_ANY)
        self.key = line.key
        #: Whether it takes several values: it then holds them as the text
        #: of the search does, quotes included.
        self.several = line.kind == "list"
        self.choices = tuple(map(quoted, choices))

    @property
    def set(self) -> bool:
        return bool(self.value.strip())

    def paste(self, text: str) -> None:
        super().paste(text)
        if self.key.strip("-+") == "tracker":
            hosts = map(host_only, split_values(self.value))
            self.value = ", ".join(map(quoted, hosts))

    def press_key(self, key: str) -> None:
        if key in ("left", "right") and self.choices:
            values = ("", *self.choices)
            here = values.index(self.value) if self.value in values else 0
            step = 1 if key == "right" else -1
            self.value = values[(here + step) % len(values)]
        elif key == "backspace" and self.value in self.choices:
            self.value = ""
        else:
            super().press_key(key)

    def written(self) -> list[str]:
        if not self.key:
            return [self.value.strip()] if self.set else []
        sign = "-" if self.key.startswith("-") else ""
        key = self.key.strip("-+")
        if not self.several:
            return [sign + written(key, self.value.strip())] if self.set else []
        parts = split_values(self.value)
        if self.key.endswith("+"):
            return [written(key, part) for part in parts]
        return [sign + written(key, *parts)] if parts else []


class _Choosing(_Words):
    """One the library has values for: the only one that announces `←` `→`."""

    hint = Hint("←→", "Known Values")

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        if not here:
            super().draw(frame, x, y, width, here=here)
            return
        Field.draw(self, frame, x, y, width, here=here)
        palette, end = frame.palette, x + width
        frame.write_right(end, y, "›", palette.soft)
        said = tail_of(typed(self.value), width - width_of(self.label) - 8)
        ink = palette.text if said else palette.faint
        start = frame.write_right(end - 3, y, said or _ANY, ink)
        # The caret follows what is typed, and comes before "any".
        frame.write(end - 3 if said else start - 1, y, "▏")
        frame.write(start - 2, y, "‹", palette.soft)


class _Yes(ChoiceField):
    def __init__(self, line: _Line) -> None:
        super().__init__(line.label, ("Any", "Yes", "No"))
        self.key = line.key

    @property
    def set(self) -> bool:
        return bool(self.chosen)

    def written(self) -> list[str]:
        return [f"{self.key}:{self.value.lower()}"] if self.chosen else []


class _Switch(SwitchField):
    def __init__(self, line: _Line) -> None:
        super().__init__(line.label, on=False)
        self.key = line.key

    @property
    def set(self) -> bool:
        return self.on

    def written(self) -> list[str]:
        return [self.key] if self.on else []


class _Range(Field):
    """A bound on each side, `←` `→` going from one to the other."""

    typing = True

    def __init__(self, line: _Line) -> None:
        super().__init__(line.label)
        self.key = line.key
        self.signs = tuple(sign for sign, _ in line.sides)
        self.words = tuple(word for _, word in line.sides)
        self.values = [""] * len(line.sides)
        self.side = 0

    @property
    def set(self) -> bool:
        return any(value.strip() for value in self.values)

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        super().draw(frame, x, y, width, here=here)
        palette = frame.palette
        start = x + width - 46
        for side, (word, value) in enumerate(
            zip(self.words, self.values, strict=True)
        ):
            at = frame.write(start + side * 24, y, word, palette.faint) + 1
            end = frame.write(at, y, typed(value) or "–", palette.text)
            if here and side == self.side:
                frame.write(end if value else at, y, "▏")

    def press_key(self, key: str) -> None:
        value = self.values[self.side]
        if key in ("left", "right"):
            step = 1 if key == "right" else -1
            self.side = (self.side + step) % len(self.values)
        elif key == "backspace":
            self.values[self.side] = value[:-1]
        elif len(key) == 1:
            key = key.translate(_AZERTY_DIGITS)
            if key.isascii() and (key.isalnum() or key in ".%"):
                self.values[self.side] = (value + key)[:_LONGEST_FIGURE]

    def written(self) -> list[str]:
        return [
            f"{self.key}:{sign}{value.strip()}"
            for sign, value in zip(self.signs, self.values, strict=True)
            if value.strip()
        ]


class _Sided(_Range):
    """A range with two bounds to go between."""

    hint = Hint("←→", "Other Bound")


type _Field = _Words | _Yes | _Switch | _Range


class FiltersWindow(SheetWindow):
    """`enter` keeps the search, `escape` puts back the one before."""

    heading: ClassVar[str] = "Filters"
    note_lines: ClassVar[int] = 2
    width: ClassVar[int] = 78
    note_width: ClassVar[int] = 68

    def __init__(self, stage: Stage, page: TorrentsPage) -> None:
        self._page = page
        self._before = page.text
        self._sections = self._built()
        self._rest = self._read(page.text)
        first = next(
            (
                number
                for number, (_, fields) in enumerate(self._sections)
                if any(field.set for field in fields)
            ),
            0,
        )
        super().__init__(stage, (self._sections[first][1],))
        self._section = first

    def _built(self) -> tuple[tuple[str, tuple[_Field, ...]], ...]:
        return tuple(
            (title, tuple(self._field(line) for line in lines))
            for title, lines in _SECTIONS
        )

    def _field(self, line: _Line) -> _Field:
        if line.kind == "range":
            return _Sided(line) if len(line.sides) > 1 else _Range(line)
        if line.kind == "yes":
            return _Yes(line)
        if line.kind == "switch":
            return _Switch(line)
        key = line.key.strip("-+")
        choices: Sequence[str] = ()
        if line.kind == "list":
            choices = self._page.values(key)
        if key == "state":
            choices = tuple(one for one in STATES if one != UNREGISTERED)
        return (_Choosing if choices else _Words)(line, choices)

    def _read(self, text: str) -> list[str]:
        """Fill the fields from `text`. What no field can hold is returned,
        and written back as it was."""
        fields = {
            field.key: field
            for _, section in self._sections
            for field in section
        }
        found = tokens(text)
        lone = sum(
            token.key == "tag"
            and not token.excluded
            and len(split_values(token.value)) == 1
            for token in found
        )
        words, rest = [], []
        for token in found:
            key = f"-{token.key}" if token.excluded else token.key
            value = token.value
            parts = split_values(value) if token.key else ()
            if key == "tag" and lone > 1 and len(parts) == 1:
                key = "tag+"
            field = fields.get(f"{key}:{value.casefold()}") or fields.get(key)
            side = -1
            if isinstance(field, _Range) and value[1:]:
                if value[0] in field.signs:
                    side = field.signs.index(value[0])
            if not token.key:
                words.append(token.text)
            elif isinstance(field, _Switch) and not field.on:
                field.on = True
            elif isinstance(field, _Words) and key == "tag+":
                held = (field.value, *map(quoted, parts))
                field.value = ", ".join(filter(None, held))
            elif isinstance(field, _Words) and not field.set and parts:
                field.value = (
                    ", ".join(map(quoted, parts))
                    if field.several
                    else unquoted(value)
                )
            elif (
                isinstance(field, _Yes)
                and not field.set
                and value.casefold() in ("yes", "no")
            ):
                field.chosen = 1 if value.casefold() == "yes" else 2
            elif (
                isinstance(field, _Range)
                and side >= 0
                and not field.values[side]
            ):
                field.values[side] = value[1:]
            else:
                rest.append(token.text)
        named = fields[""]
        assert isinstance(named, _Words)
        named.value = " ".join(words)
        return rest

    def _text(self) -> str:
        fields = [field for _, section in self._sections for field in section]
        words = [field for field in fields if not field.key]
        others = [field for field in fields if field.key]
        parts = [part for one in words + others for part in one.written()]
        return " ".join(parts + self._rest)

    # -- the image -----------------------------------------------------------

    @property
    def action(self) -> str:
        return "Done"

    def ready(self) -> bool:
        return True

    def confirm(self) -> None:
        self._page.apply_pending()
        self.stage.close()

    def notes(self) -> Sequence[Note]:
        palette = self.stage.palette
        said, ink = self._page.notice, palette.warning
        if crossed := self._page.impossible:
            said = f"! {crossed}"
        elif not said:
            key = getattr(self.field, "key", "").strip("-+")
            said, ink = _HELP.get(key, ""), palette.faint
        text = self._page.text
        return (said, ink), (f"/ {typed(text)}" if text else "", palette.soft)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette, page = frame.palette, self._page
        y = self.title(frame, x, y, width, self.heading)
        said = f"All {counted(page.held)} torrents"
        if page.text:
            said = f"{counted(page.found)} of {counted(page.held)} torrents"
        ink = palette.soft if page.found else palette.warning
        frame.write_centred(x, y, width, said, ink)
        self._draw_sections(frame, x, y + 2, width)
        (section,) = self.groups
        y = self._draw_group(frame, x + 2, y + 4, width - 4, section, _LINES)
        y = self._draw_notes(frame, x + 5, y)
        done = (self.action, self._press_action)
        return self.buttons(frame, x + 2, y, width - 4, done)

    def _draw_sections(self, frame: Frame, x: int, y: int, width: int) -> None:
        palette = frame.palette
        taken = sum(width_of(title) + 5 for title, _ in self._sections) - 5
        at = x + (width - taken) // 2
        for number, (title, fields) in enumerate(self._sections):
            here = number == self._section
            ink = palette.text if here else palette.faint
            end = frame.write(at, y, title, ink, bold=here)
            # What filters already shows without opening its section.
            used = sum(field.set for field in fields)
            if used:
                frame.write(end + 1, y, str(used), palette.warning)
            if here:
                for column in range(at, at + width_of(title)):
                    part = (column - at) / width_of(title)
                    colour = across(palette.brand, part)
                    frame.put(column, y + 1, "━", colour)
            press = partial(self._open_section, number)
            self.zones.append(Zone(at - 1, y, end + 2, y + 2, press))
            at = end + 5

    def hints(self) -> Sequence[Hint | None]:
        clear = (None, Hint("ctrl r", "Clear All"))
        return (
            Hint("↑↓", "Move"),
            *([self.field.hint] if self.field.hint else ()),
            Hint(BOTH_TABS, "Section"),
            *(clear if self._page.text else ()),
            None,
            Hint("enter", "Done"),
            Hint("esc", "Cancel"),
        )

    # -- keys and pointer ----------------------------------------------------

    def _open_section(self, number: int) -> None:
        self._section = number % len(self._sections)
        fields = self._sections[self._section][1]
        self.groups, self.fields = (fields,), list(fields)
        self.field = fields[0]

    def cancel(self) -> None:
        self._page.search(self._before, pause=0)
        super().cancel()

    def press_key(self, key: str) -> bool:
        if key in ("tab", "shift+tab"):
            self._open_section(self._section + (1 if key == "tab" else -1))
        elif key == "ctrl+r":
            self._clear()
        else:
            before = self._text()
            super().press_key(key)
            self._write(before)
        return True

    def _clear(self) -> None:
        self._rest = []
        self._sections = self._built()
        self._open_section(self._section)
        self._page.search("", pause=0)

    def paste(self, text: str) -> None:
        before = self._text()
        super().paste(text)
        self._write(before)

    def _press_field(self, field: Field) -> None:
        before = self._text()
        super()._press_field(field)
        self._write(before)

    def _write(self, before: str) -> None:
        text = self._text()
        if text != before:
            self._page.search(text)

"""The connection sheet: one instance to reach, tried before it is saved."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from functools import partial

from qbit_core.errors import InvalidInputError
from qbit_core.qbit.client import failure_text
from qbit_ops.config import ConfigError
from qbit_ops.connecting import (
    Current,
    Outcome,
    Saved,
    Tried,
    Typed,
    already_there,
    first_connection,
    masked_address,
    reads_as_address,
    save_tried,
    shown_address,
    try_typed,
)
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.frame import Frame, spelled, tail_of, width_of
from qbit_ops.tui.canvas.sheet import (
    ChoiceField,
    Field,
    Note,
    SheetWindow,
    TextField,
)
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import capped
from qbit_ops.tui.client_guard import HALTED_REFUSAL
from qbit_ops.tui.state import ConnectionState

_METHODS = ("User and Password", "API Key")
# As many lines as the sheet of an 80x24 screen has room for.
_ORIGIN_LINES = 9

Connected = Callable[[Typed, Saved, str], None]
"""Told what was typed, what was written and the version that answered."""


class AddressField(TextField):
    """An address, without what it may hold to open an account."""

    def shown(self) -> str:
        return spelled(masked_address(self.value), end=True)


class SecretField(TextField):
    """Typed as dots, one per character."""

    def shown(self) -> str:
        return "•" * len(self.value)

    def paste(self, text: str) -> None:
        self.value += text.partition("\n")[0].rstrip("\r")


class UserField(TextField):
    """Faint, and passed over, when a key signs in."""

    off = False

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        if not self.off:
            super().draw(frame, x, y, width, here=here)
            return
        faint = frame.palette.faint
        frame.write(x, y, self.label, faint)
        room = width - 2 - width_of(self.label) - 2
        said = tail_of(self.shown(), room) or self.placeholder
        frame.write_right(x + width - 1, y, said, faint)


class ConnectWindow(SheetWindow):
    """A first install, a new instance, or the connection of one.

    Nothing is written before a try succeeded, unless nothing answered and
    the button says so; `esc` writes nothing.
    """

    width = 62
    note_lines = 3
    note_width = 52

    def __init__(
        self,
        stage: Stage,
        *,
        connected: Connected,
        first_run: bool = False,
        editing: str | None = None,
        saved: Current | None = None,
        names: Collection[str] = (),
    ) -> None:
        self._first_run = first_run
        self._editing = editing
        if saved is None:
            saved = first_connection() if first_run else Current()
        self._saved = saved
        self._names = frozenset(names) - {editing}
        self._connected = connected
        self._testing = False
        self._left = False
        #: What was typed for the last try, and what it left to say and do.
        self._last: tuple[Typed, Tried | None] | None = None
        self._outcome: tuple[Note, ...] = ()
        self._offer: str | None = None
        #: What the server refused, and what was said of it: the same values
        #: are not sent again from this window.
        self._refused: dict[Typed, tuple[Note, ...]] = {}
        self.address = AddressField("Address", placeholder="https://host:8080")
        self.address.value = self._saved.address
        self.name = TextField("Name", placeholder="home, seedbox…")
        self.name.value = editing or ""
        self.method = ChoiceField("Sign In With", _METHODS)
        self.method.chosen = int(self._saved.with_key)
        # A new connection suggests a name, and uses it if none is typed. A
        # saved one keeps its own, an empty one included.
        self.user = UserField("User", placeholder="" if editing else "admin")
        self.user.value = self._saved.user if editing else ""
        self.secret = SecretField("Password")
        self._with_key = self._saved.with_key
        first: list[Field] = [self.address]
        if not first_run:
            first.append(self.name)
        super().__init__(stage, [first, [self.method, self.user, self.secret]])
        self.heading = "Edit Connection" if editing else "Add an Instance"
        if first_run:
            self.heading = "Connect to qBittorrent"
            # Nothing is behind but the welcome, which is meant to be seen.
            self.veil = 0.0
            self.shades = False
        self._follow_method()

    # -- what the sheet says ------------------------------------------------

    def _typed(self) -> Typed:
        with_key = self.method.chosen == 1
        return Typed(
            address=self.address.value.strip(),
            # The suggestion stands only while the screen shows it.
            user=(self.user.value or self.user.placeholder).strip(),
            password="" if with_key else self.secret.value,
            api_key=self.secret.value if with_key else "",
            with_key=with_key,
            name=None if self._first_run else self.name.value.strip(),
            previous=self._editing,
        )

    @property
    def _current(self) -> bool:
        """Whether the last try was of what the fields hold now."""
        return self._last is not None and self._last[0] == self._typed()

    @property
    def action(self) -> str:
        return (self._offer if self._current else None) or "Connect"

    @property
    def frozen(self) -> bool:
        return self._testing

    @property
    def way_out(self) -> str:
        return "Quit" if self._first_run else "Cancel"

    def cancel(self) -> None:
        self._left = True
        if self._first_run:
            self.stage.quit()
        else:
            self.stage.close()

    @property
    def _taken(self) -> bool:
        return self.name.value.strip() in self._names

    def ready(self) -> bool:
        if not reads_as_address(self.address.value) or self._testing:
            return False
        if self._typed() in self._refused:
            return False
        return self._first_run or bool(
            self.name.value.strip() and not self._taken
        )

    def notes(self) -> Sequence[Note]:
        palette = self.stage.palette
        if self._testing:
            where = shown_address(self.address.value.strip())
            return ((f"Reaching {spelled(where)}…", palette.soft),)
        if not self._first_run and self._taken:
            name = self.name.value.strip()
            said = f"There is already an instance named {name}."
            return ((spelled(said), palette.warning),)
        if self.address.value and not reads_as_address(self.address.value):
            said = "Use a full address, like https://host:8080."
            return ((said, palette.soft),)
        if refused := self._refused.get(self._typed()):
            return refused
        return self._outcome if self._current else self._origin()

    def _origin(self) -> tuple[Note, ...]:
        """What was found of the saved connection, while its address is the
        one on screen."""
        note = self._saved.note
        if not note or self.address.value != self._saved.address:
            return ()
        rows = capped(spelled(note), self.note_width, _ORIGIN_LINES)
        return tuple((row, self.stage.palette.soft) for row in rows)

    # -- the image -----------------------------------------------------------

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        if self._first_run and narrow.small(frame.width, frame.height):
            # Over the footer, so the name stays in sight above it.
            return (frame.width - width) // 2, frame.height - 3 - height
        # Stands where two lines of notes would put it, as drawn: a third
        # one lengthens it downwards.
        x, y = super().place(frame, width, height - 1)
        if self._first_run:
            x = frame.width - width - 4
        return x, y

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self._follow_method()
        return super().body(frame, x, y, width)

    # -- keys ------------------------------------------------------------------

    def press_key(self, key: str) -> bool:
        super().press_key(key)
        self._follow_method()
        if self.field is self.user and self.user.off:
            back = key in ("up", "shift+tab")
            self.field = self.method if back else self.secret
        return True

    def _follow_method(self) -> None:
        """The secret field is the one of the way to sign in; what was typed
        for the other is dropped."""
        with_key = self.method.chosen == 1
        if with_key != self._with_key:
            self._with_key = with_key
            self.secret.value = ""
        self.user.off = with_key
        self.secret.label = "API Key" if with_key else "Password"
        unchanged = self._editing and with_key == self._saved.with_key
        placeholder = "from qBittorrent 5.2" if with_key else ""
        self.secret.placeholder = "unchanged" if unchanged else placeholder

    # -- the try and the writing ---------------------------------------------

    def confirm(self) -> None:
        typed = self._typed()
        if self._stopped:
            self._say_stopped(typed)
            return
        if self.action != "Connect" and self._last and self._last[1]:
            tried = self._last[1]
            self._save(typed, tried, replacing=self.action == "Replace")
            return
        self._last, self._offer = (typed, None), None
        hold = self.stage.hold
        self._testing = True

        def work() -> Tried:
            return try_typed(typed, hold, self._wanted)

        if not self.stage.run(work, partial(self._take, typed)):
            self._testing = False
            said = "An earlier connection test is still running."
            self._outcome = ((said, self.stage.palette.warning),)

    @property
    def _stopped(self) -> bool:
        """An internal error stopped the TUI: nothing more is tried, nor
        saved."""
        return self.stage.state.connection is ConnectionState.HALTED

    def _say_stopped(self, typed: Typed) -> None:
        self._last, self._offer = (typed, None), None
        self._outcome = ((HALTED_REFUSAL, self.stage.palette.warning),)

    def _left_behind(self) -> bool:
        if self._left or self.stage.leaving():
            return True
        return self.stage.window is not self

    def _wanted(self) -> bool:
        return not (self._stopped or self._left_behind())

    def _take(
        self, typed: Typed, tried: Tried | None, error: Exception | None
    ) -> None:
        self._testing = False
        if self._left_behind():
            return
        if self._stopped:
            self._say_stopped(typed)
            return
        palette = self.stage.palette
        self._last = (typed, tried)
        if tried is None:
            said = (
                str(error)
                if isinstance(error, ConfigError | InvalidInputError | OSError)
                else "Unexpected error. Nothing was saved."
            )
            self._outcome = ((spelled(said), palette.warning),)
        elif tried.outcome is Outcome.CONNECTED:
            self._save(typed, tried, replacing=False)
        elif tried.outcome is Outcome.UNANSWERED:
            self._offer = "Save Anyway"
            self._outcome = (
                ("No answer. Is qBittorrent running,", palette.warning),
                ("and the port right?", palette.warning),
                ("You can save it and connect later.", palette.soft),
            )
        elif tried.outcome is Outcome.REFUSED:
            said_of = self._refusal(typed, tried.why)
            self._outcome = self._refused[typed] = said_of
        else:
            said = f"{tried.why} Nothing was saved."
            self._outcome = ((spelled(said), palette.warning),)

    def _refusal(self, typed: Typed, why: str) -> tuple[Note, ...]:
        palette = self.stage.palette
        if "banned" in why:
            return (
                ("qBittorrent has banned this address.", palette.error),
                ("Nothing was saved. Wait an hour, or", palette.soft),
                ("restart qBittorrent.", palette.soft),
            )
        if "does not take an API key" in why:
            return (
                ("This qBittorrent is older than 5.2,", palette.warning),
                ("which API keys need. Sign in with a user", palette.soft),
                ("and a password instead.", palette.soft),
            )
        if typed.with_key:
            return (("Wrong API key. Nothing was saved.", palette.error),)
        return (
            ("Wrong user or password. Nothing was saved.", palette.error),
            ("After a few refusals, qBittorrent blocks", palette.soft),
            ("your address.", palette.soft),
        )

    def _save(self, typed: Typed, tried: Tried, *, replacing: bool) -> None:
        palette = self.stage.palette
        try:
            written = save_tried(
                typed,
                tried,
                replacing=replacing,
                written=partial(self.stage.leave, typed),
            )
        except Exception as error:
            there = already_there(error)
            if there and not replacing:
                self._offer = "Replace"
                self._outcome = tuple(
                    (
                        tail_of(spelled(line, end=True), self.note_width),
                        palette.warning,
                    )
                    for line in there
                )
                return
            said = (
                failure_text(error)
                if isinstance(error, ConfigError | InvalidInputError | OSError)
                else "Unexpected error."
            )
            self._offer = None
            self._outcome = (
                (spelled(f"Nothing was saved. {said}"), palette.error),
            )
            return
        self.stage.close()
        version = tried.version if tried.outcome is Outcome.CONNECTED else ""
        self._connected(typed, written, version)

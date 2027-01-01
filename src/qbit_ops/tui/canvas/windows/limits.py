"""The speed limits of some torrents."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from qbit_core.errors import InvalidInputError
from qbit_core.shared.parsers import (
    UNLIMITED_RATE,
    parse_rate,
)
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import whole_rate
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.sheet import Field
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.windows.change import (
    ChangeSheet,
    Rank,
    Ranked,
    Target,
    done,
)
from qbit_ops.tui.mutations import ActionOutcome, TorrentRequest

_MIB = 1024**2
_OFFERED = (UNLIMITED_RATE, _MIB, 5 * _MIB, 10 * _MIB, 25 * _MIB)
#: What may be typed in a limit: a figure and its unit.
_TYPED = frozenset("0123456789.kmgib")
#: Longer than any rate worth writing.
_LONGEST = 10


class _Limit(Field):
    """A limit: one of a few, or typed with its unit."""

    typing = True
    hint = Hint("←→", "Change")

    def __init__(self, label: str, read: Iterable[int]) -> None:
        super().__init__(label)
        # A limit read below zero is no limit, as zero is.
        current = {max(UNLIMITED_RATE, limit) for limit in read}
        #: `None` when the torrents do not share one.
        self.current = current.pop() if len(current) == 1 else None
        self.value = self.current
        self.typed = ""
        offered: set[int] = set(_OFFERED)
        if self.current is not None:
            offered.add(self.current)
        self._offered = sorted(offered)

    @property
    def unfinished(self) -> bool:
        """Something typed that is no rate."""
        return bool(self.typed) and self._parsed() is None

    def _parsed(self) -> int | None:
        try:
            return parse_rate(self.typed)
        except InvalidInputError:
            return None

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        super().draw(frame, x, y, width, here=here)
        palette, end = frame.palette, x + width
        if self.typed:
            said = self.typed + ("▏" if here else "")
        elif self.value is None:
            said = "Several"
        elif self.value == UNLIMITED_RATE:
            said = "No Limit"
        else:
            said = whole_rate(self.value)
        if here:
            frame.write_right(end, y, "›", palette.soft)
            end -= 2
        start = frame.write_right(end, y, said, palette.text, bold=here)
        if here:
            frame.write(start - 2, y, "‹", palette.soft)

    def press_key(self, key: str) -> None:
        if key in ("left", "right"):
            self._step(1 if key == "right" else -1)
            return
        if key == "backspace":
            self.typed = self.typed[:-1]
        elif key.lower() in _TYPED and len(self.typed) < _LONGEST:
            self.typed += key
        else:
            return
        parsed = self._parsed()
        self.value = self.current if parsed is None else parsed

    def _step(self, step: int) -> None:
        self.typed = ""
        rates = self._offered
        if self.value in rates:
            at = rates.index(self.value) + step
        else:
            at = 0 if step > 0 else -1
        self.value = rates[at % len(rates)]

    def paste(self, text: str) -> None:
        self.typed = ""
        for key in text.strip()[:_LONGEST]:
            self.press_key(key)

    @property
    def changed(self) -> int | None:
        """The limit to set, `None` to leave each torrent its own."""
        return None if self.value == self.current else self.value


class LimitsWindow(ChangeSheet):
    heading = "Speed Limits"
    #: That of a rate typed without its unit.
    lines_for_one = 1

    def __init__(self, stage: Stage, target: Target) -> None:
        torrents = target.torrents
        each = " per Torrent" if len(torrents) > 1 else ""
        self._up = _Limit(f"Upload{each}", (t.upload_limit for t in torrents))
        self._down = _Limit(
            f"Download{each}", (t.download_limit for t in torrents)
        )
        super().__init__(stage, target, [[self._up, self._down]])

    def hints(self) -> Sequence[Hint | None]:
        shown = list(super().hints())
        # A rate can be typed, with its unit, in either field.
        if not self.frozen:
            shown.insert(1, Hint("type", "Your Own"))
        return shown

    def requests(self) -> Sequence[TorrentRequest]:
        up, down = self._up, self._down
        if up.unfinished or down.unfinished:
            return ()
        if up.changed is None and down.changed is None:
            return ()
        return (
            TorrentRequest(
                "throttle",
                self.target.hashes,
                download_limit=down.changed,
                upload_limit=up.changed,
            ),
        )

    def remarks(self) -> Sequence[Ranked]:
        said = list(super().remarks())
        if self._up.unfinished or self._down.unfinished:
            hint = "Write its unit too: 750KB or 3MiB."
            warning = self.stage.palette.warning
            said.append(Ranked(Rank.STANDS, hint, warning))
        return said

    def paste(self, text: str) -> None:
        field = self.field
        if isinstance(field, _Limit) and not self.frozen:
            field.paste(text)

    def said(self, outcome: ActionOutcome) -> str:
        (plan,) = outcome.sent
        return done(plan)

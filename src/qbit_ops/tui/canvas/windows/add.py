"""Add a torrent: a magnet link, a URL or a `.torrent` file."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

from qbit_core.features.torrent_import import (
    AddOutcome,
    AddSource,
    TorrentImportError,
    is_absolute_path,
)
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.selection import normalize_tokens
from qbit_ops.tui.canvas.frame import tail_of
from qbit_ops.tui.canvas.sheet import (
    ChoiceField,
    Note,
    SheetWindow,
    SwitchField,
    TextField,
)
from qbit_ops.tui.canvas.stage import MOVING, STILL, Stage, reason
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import FreshAddPlan

#: Seconds without a change before the instance is asked about a source.
_PAUSE = 0.5
_NO_CATEGORY = "None"


class _Request(NamedTuple):
    source: str
    category: str | None
    folder: str | None


class AddWindow(SheetWindow):
    """What would be added is read again after each change, and only what
    was read and is on screen can be added."""

    heading = "Add a Torrent"
    note_lines = 3

    def __init__(self, stage: Stage, source: str = "") -> None:
        self._source = TextField(placeholder="Magnet, URL or .torrent file")
        known = stage.state.categories_available
        self._category = ChoiceField("Category", [_NO_CATEGORY, *known])
        self._starts = SwitchField("Start Right Away", on=True)
        self._tags = TextField("Tags", placeholder="none")
        self._folder = TextField("Folder", placeholder="the category's own")
        super().__init__(
            stage,
            (
                (self._source,),
                (self._category, self._starts, self._tags, self._folder),
            ),
        )
        self._lists_asked = self._ask_lists()
        self._asked: _Request | None = None
        self._ask_at = float("inf")
        self._plan: FreshAddPlan | None = None
        self._listing = 0
        self._refusal = ""
        self._again = False
        self._sending = False
        self._source.paste(source)

    # -- what would be added -------------------------------------------------

    def advance(self) -> None:
        """A change forgets what was read, then a pause reads it again."""
        controller = self.stage.controller
        if not self._lists_asked:
            self._lists_asked = self._ask_lists()
        request, now = self._request(), self.stage.now
        if request != self._asked or self._is_left_behind():
            self._asked, self._plan, self._refusal = request, None, ""
            self._again = False
            self._listing = controller.listed_client_identity
            self._ask_at = now + _PAUSE if request else float("inf")
        if request is None or now < self._ask_at:
            return

        def take(plan: FreshAddPlan | None, error: Exception | None) -> None:
            if request == self._asked:
                self._take_plan(plan, error)

        asked = self.stage.run(
            lambda: controller.collect_add_plan(*request), take
        )
        self._ask_at = float("inf") if asked else now + _PAUSE

    def _take_plan(
        self, plan: FreshAddPlan | None, error: Exception | None
    ) -> None:
        self._plan, self._ask_at = plan, float("inf")
        if error is not None:
            self._refusal = reason(error)
            # A source badly written stays so until it is changed.
            self._again = not isinstance(error, TorrentImportError)
        elif not self._is_current():
            self.stage.refresh()

    def _is_current(self) -> bool:
        """Whether it was read from the instance the page shows."""
        controller = self.stage.controller
        return self._plan is not None and controller.lists_client_of(self._plan)

    def _is_left_behind(self) -> bool:
        """Whether the page was read by another client since: the one of
        the plan will not come back."""
        listing = self.stage.controller.listed_client_identity
        waits = self._plan is None or self._sending or self._is_current()
        return not waits and listing != self._listing

    def pace(self) -> float:
        waits = self._request() != self._asked or self._ask_at < float("inf")
        return MOVING if waits else min(STILL, super().pace())

    def _request(self) -> _Request | None:
        source, folder = as_source(self._source.value), self._folder.value
        if not source or self._mistake():
            return None
        category = self._category.value if self._category.chosen else None
        return _Request(source, category, folder.strip() or None)

    def _mistake(self) -> str:
        """What is wrong with the fields, before the instance is asked."""
        folder = self._folder.value.strip()
        if self._source.value.strip() and not as_source(self._source.value):
            return "This is none of those yet"
        if folder and not is_absolute_path(folder):
            return "Write the whole path of the folder"
        if any(is_link(tag) for tag in self._tag_names()):
            return "A tag cannot be a link"
        return ""

    def _tag_names(self) -> tuple[str, ...]:
        return normalize_tokens(self._tags.value.split(","))

    def _ask_lists(self) -> bool:
        return self.stage.run(
            self.stage.controller.collect_instance_lists, self._take_lists
        )

    def _take_lists(
        self,
        lists: tuple[tuple[str, ...], tuple[str, ...]] | None,
        error: Exception | None,
    ) -> None:
        if lists is not None:
            self.stage.controller.apply_instance_lists_success(*lists)
            self._category.offer((_NO_CATEGORY, *lists[0]))
        elif len(self._category.options) == 1:
            self._category.offer(("could not be read",))

    def notes(self) -> Sequence[Note]:
        palette = self.stage.palette
        if self._sending:
            return [("Adding…", palette.soft)]
        if self._mistake():
            return [(self._mistake(), palette.warning)]
        if self._refusal:
            return [(self._refusal, palette.error)]
        if self._plan is None:
            return []
        plan = self._plan.plan
        (source,) = plan.sources
        told = [(_name(source), palette.text)]
        if not self._is_current():
            return [*told, ("Reading the library…", palette.soft)]
        if not plan.ready:
            return [*told, ("Already here", palette.warning)]
        where = "qBittorrent chooses the folder"
        if plan.save_path:
            room = self.note_width - 3
            where = f"In {tail_of(visible(plan.save_path), room)}"
        return [*told, (_size(source), palette.soft), (where, palette.soft)]

    # -- adding it -------------------------------------------------------------

    @property
    def action(self) -> str:
        return "Try Again" if self._again else "Add"

    @property
    def frozen(self) -> bool:
        return self._sending

    def ready(self) -> bool:
        if self._request() != self._asked:
            return False
        if self._again:
            return True
        plan = self._plan
        return plan is not None and self._is_current() and bool(plan.plan.ready)

    def confirm(self) -> None:
        if self._again:
            # Read again first: it may have been added after all.
            self._asked = None
            return
        request, plan, stage = self._asked, self._plan, self.stage
        assert request is not None and plan is not None
        tags, stopped = self._tag_names(), not self._starts.on
        self._sending = True
        if not stage.run(
            lambda: stage.controller.apply_add_plan(
                plan,
                category=request.category,
                save_path=request.folder,
                tags=tags,
                stopped=stopped,
                still_wanted=lambda: (
                    stage.window is self and not stage.leaving()
                ),
            ),
            lambda outcome, error: self._take_outcome(plan, outcome, error),
        ):
            self._sending = False
            self._refuse("not added, another request is not over")

    def _take_outcome(
        self,
        plan: FreshAddPlan,
        outcome: AddOutcome | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        self.stage.refresh()
        (source,), shows = plan.plan.sources, self.stage.window is self
        if outcome is not None and outcome.status != "failed":
            self.stage.tell(_added(source, outcome))
            if shows:
                self.stage.close()
            return
        said = "not added"
        if error is not None:
            said = reason(error)
        elif outcome is not None:
            said = visible(outcome.message)
        elif shows:
            said = "not added, the connection changed"
        if shows:
            self._refuse(said)
        else:
            self.stage.warn(f"{_name(source)}: {said}")

    def _refuse(self, said: str) -> None:
        self._refusal = said[:1].upper() + said[1:]
        self._plan, self._again = None, True

    def paste(self, text: str) -> None:
        """A whole source takes the place of the one before."""
        source, here = as_source(text), self.field
        whole = is_link(source) or is_absolute_path(source)
        free = here is self._source or not here.typing
        if whole and free and not self.frozen:
            self.field, self._source.value = self._source, ""
        super().paste(text)


def _name(source: AddSource) -> str:
    return visible(source.name or source.host or "A torrent without a name")


def _size(source: AddSource) -> str:
    if source.kind == "url":
        return "What it holds is known once it is fetched"
    if source.size is None:
        return "Its size comes with its metadata"
    return format_bytes(source.size)


def _added(source: AddSource, outcome: AddOutcome) -> str:
    if outcome.status == "sent":
        return f"qBittorrent fetches a torrent from {_name(source)}"
    if outcome.status == "pending":
        return f"{_name(source)} waits for its metadata"
    return f"Added {_name(source)}"


def is_link(text: str) -> bool:
    return "://" in text or text.lower().startswith("magnet:")


def as_source(text: str) -> str:
    """What `text` would add, as `torrents add` takes it: empty when it does
    not look like a source. A file dropped on a terminal comes quoted, or
    with its spaces and its brackets escaped."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1].strip()
    elif not re.match(r"[a-z]:\\|\\\\", text, re.IGNORECASE):
        text = re.sub(r"\\(.)", r"\1", text)
    if text.lower().startswith(("magnet:?", "http://", "https://")):
        return text
    return text if text.lower().endswith(".torrent") else ""

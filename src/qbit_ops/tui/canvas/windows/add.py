"""Add torrents: a magnet link, a URL, a `.torrent` file, or a folder or
a `.zip` of them."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import PurePath, PurePosixPath
from typing import NamedTuple

from qbit_core.features.torrent_import import (
    NOT_SENT_MESSAGE,
    AddOutcome,
    AddSource,
    TorrentImportError,
    TorrentImportPlan,
    TorrentImportResult,
    is_absolute_path,
)
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.selection import normalize_tags
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    tail_of,
    width_of,
)
from qbit_ops.tui.canvas.sheet import (
    ChoiceField,
    Field,
    Note,
    SheetWindow,
    SwitchField,
    TextField,
)
from qbit_ops.tui.canvas.stage import (
    MOVING,
    NO_ANSWER,
    STILL,
    Stage,
    reason,
)
from qbit_ops.tui.data import UNEXPECTED
from qbit_ops.tui.mutations import FreshAddPlan, FreshImportPlan
from qbit_ops.tui.state import TuiController

#: Seconds without a change before the instance is asked about a source.
_PAUSE = 0.5
_NO_CATEGORY = "None"
#: Far past any name a file system takes, far short of what slows a screen.
_NAME_LIMIT = 1024


class _Request(NamedTuple):
    source: str
    category: str | None
    folder: str | None
    #: The instance chosen to receive it, all together. Else empty.
    to: str


class _Start(SwitchField):
    """On for one torrent and off for many, as `torrents add` and
    `torrents import` are, until it is turned by hand."""

    def __init__(self) -> None:
        super().__init__("Start Right Away", on=True)
        self.turned = False

    def press_key(self, key: str) -> None:
        self.turned = self.turned or key in ("space", "left", "right")
        super().press_key(key)

    def click(self) -> None:
        self.turned = True
        super().click()


class _Receiver(Field):
    """The instance that receives: said, not chosen."""

    def __init__(self, name: str) -> None:
        super().__init__("Instance")
        self.name = name

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        super().draw(frame, x, y, width, here=here)
        room = width - width_of(self.label) - 6
        frame.write_right(x + width, y, clipped(spelled(self.name), room))


class AddWindow(SheetWindow):
    """What would be added is read again after each change, and only what
    was read and is on screen can be added."""

    heading = "Add Torrents"
    note_lines = 3

    def __init__(self, stage: Stage, source: str = "") -> None:
        self._source = TextField(
            placeholder="Magnet, URL, .torrent, folder or .zip"
        )
        #: All together, the instance which receives is chosen among those
        #: which answer. None while one instance is on screen.
        self._to: ChoiceField | None = None
        receiver: tuple[Field, ...] = ()
        if together.shown(stage):
            names = [each.name for each in together.members(stage)]
            self._to = ChoiceField("Instance", names)
            receiver = (self._to,)
        self._listed = "" if self._to is None else self._to.value
        member = None if self._to is None else stage.member
        state = member(self._listed).state if member else stage.state
        known = state.categories_available
        self._category = ChoiceField("Category", [_NO_CATEGORY, *known])
        self._starts = _Start()
        self._tags = TextField("Tags", placeholder="none")
        self._folder = TextField("Folder", placeholder="the category's own")
        fields = (self._category, self._starts, self._tags, self._folder)
        super().__init__(stage, ((self._source,), (*receiver, *fields)))
        self._lists_asked = self._ask_lists()
        self._asked: _Request | None = None
        self._ask_at = float("inf")
        self._plan: FreshAddPlan | FreshImportPlan | None = None
        #: What the folder or `.zip` of `_plan` holds, one (text, ink) each.
        self._counts: list[tuple[str, str]] = []
        #: What an add that did not wholly succeed has done, likewise.
        self._report: list[tuple[str, str]] = []
        self._listing = 0
        self._refusal = ""
        self._again = False
        self._sending = False
        self._source.paste(source)
        self._follow_source()
        self._name_receiver()

    # -- what would be added -------------------------------------------------

    def changes(self) -> Sequence[TuiController]:
        return (self._controller,)

    @property
    def _controller(self) -> TuiController:
        """The connection of the instance which receives."""
        member = self.stage.member
        if self._to is None or member is None:
            return self.stage.controller
        return member(self._to.value)

    def _follow_receiver(self) -> None:
        """The categories offered are those of the instance which
        receives."""
        if self._to is None or self._to.value == self._listed:
            return
        self._listed = self._to.value
        known = self._controller.state.categories_available
        self._category.offer((_NO_CATEGORY, *known))
        self._lists_asked = False

    def _name_receiver(self) -> None:
        """With several instances, the first row under the source names the
        one on screen. It takes no cursor."""
        if self._to is not None:
            return
        name = self.stage.controller.instance_name
        if name is None or len(self.stage.instances()) < 2:
            return
        sources, fields = self.groups
        if not isinstance(fields[0], _Receiver):
            self.groups = (sources, (_Receiver(name), *fields))

    def _press_field(self, field: Field) -> None:
        if not isinstance(field, _Receiver):
            super()._press_field(field)

    def _follow_source(self) -> None:
        """Until the switch is turned, it says what the source will do."""
        if not self._starts.turned:
            self._starts.on = not is_batch(as_source(self._source.value))

    def advance(self) -> None:
        """A change forgets what was read, then a pause reads it again."""
        # The instances may be listed after the window opens.
        self._name_receiver()
        self._follow_receiver()
        controller = self._controller
        if not self._lists_asked:
            self._lists_asked = self._ask_lists()
        request, now = self._request(), self.stage.now
        if request != self._asked or self._is_left_behind():
            self._asked, self._plan, self._refusal = request, None, ""
            self._again, self._report = False, []
            self._listing = controller.listed_client_identity
            self._ask_at = now + _PAUSE if request else float("inf")
        if request is None or now < self._ask_at:
            return

        def take(
            plan: FreshAddPlan | FreshImportPlan | None,
            error: Exception | None,
        ) -> None:
            if request == self._asked:
                self._take_plan(plan, error)

        asked = self.stage.run(lambda: self._collect(controller, request), take)
        self._ask_at = float("inf") if asked else now + _PAUSE

    def _collect(
        self, controller: TuiController, request: _Request
    ) -> FreshAddPlan | FreshImportPlan | None:
        if not is_batch(request.source):
            return controller.mutations.collect_add_plan(
                request.source, request.category, request.folder
            )
        # A long reading stops with the window, or with another source.
        return controller.mutations.collect_import_plan(
            request.source,
            lambda: request == self._asked and self._still_shown(),
        )

    def _still_shown(self) -> bool:
        return self.stage.window is self and not self.stage.leaving()

    def _take_plan(
        self,
        plan: FreshAddPlan | FreshImportPlan | None,
        error: Exception | None,
    ) -> None:
        self._plan, self._ask_at = plan, float("inf")
        if error is not None:
            self._refusal = self._explained(error)
            # A source badly written stays so until it is changed.
            self._again = not isinstance(error, TorrentImportError)
            return
        if plan is None:
            # The reading was given up halfway: read it again.
            self._asked = None
            return
        if isinstance(plan, FreshImportPlan):
            self._counts = self._counted(plan.plan)
        if not self._is_current():
            self.stage.refresh()

    def _explained(self, error: Exception) -> str:
        """Why a source was refused, without the path typed above: it may
        hold a key, and leaves no room for the reason."""
        assert self._asked is not None
        said = reason(error)
        if not is_batch(self._asked.source):
            return said
        if said not in (UNEXPECTED, NO_ANSWER):
            path = str(PurePath(self._asked.source))
            said = _safe(failure_text(error).replace(path, "the source"))
        return said[:1].upper() + said[1:]

    def _counted(self, plan: TorrentImportPlan) -> list[tuple[str, str]]:
        """What would be added, what is left aside and what cannot be
        read."""
        ready = len(plan.ready)
        if ready:
            head = f"{ready} new torrent{_s(ready)}"
            sizes = [c.size for c in plan.ready if c.size is not None]
            if len(sizes) == ready:
                head += f", {format_bytes(sum(sizes))}"
            told = [(head, "text")]
        elif plan.discovered:
            told = [("No new torrent", "warning")]
        else:
            told = [("No .torrent file in it", "warning")]
        here, twice = len(plan.existing_hashes), len(plan.duplicate_hashes)
        aside = [f"{here} already here"] if here else []
        if twice:
            aside.append(f"{twice} duplicate{_s(twice)}")
        if aside:
            told.append((f"{', '.join(aside)}, skipped", "soft"))
        if plan.invalid_entries:
            names = ""
            for issue in plan.invalid_entries:
                names += f", {_file_name(issue.source_name)}"
                if width_of(names) > self.note_width:
                    break
            count = len(plan.invalid_entries)
            told.append((f"{count} unreadable: {names[2:]}", "warning"))
        return told

    def _is_current(self) -> bool:
        """Whether it was read from the instance the page shows."""
        mutations = self._controller.mutations
        return self._plan is not None and mutations.lists_client_of(self._plan)

    def _is_unlisted(self) -> bool:
        """Whether another client than the one of the plan read the page. It
        may not be read again for long: that is said, not waited for."""
        waits = self._plan is None or self._sending or self._is_current()
        return not waits

    def _is_left_behind(self) -> bool:
        """Whether the page was read by another client since: the one of
        the plan will not come back."""
        listing = self._controller.listed_client_identity
        return self._is_unlisted() and listing != self._listing

    def pace(self) -> float:
        waits = self._request() != self._asked or self._ask_at < float("inf")
        return MOVING if waits else min(STILL, super().pace())

    def _request(self) -> _Request | None:
        source, folder = as_source(self._source.value), self._folder.value
        if not source or self._mistake():
            return None
        to = "" if self._to is None else self._to.value
        if is_batch(source):
            # What a folder holds does not depend on where it lands.
            return _Request(source, None, None, to)
        return _Request(source, self._chosen(), folder.strip() or None, to)

    def _chosen(self) -> str | None:
        return self._category.value if self._category.chosen else None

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
        return normalize_tags((self._tags.value,))

    def _ask_lists(self) -> bool:
        controller = self._controller
        return self.stage.run(
            controller.collect_instance_lists,
            lambda lists, error: self._take_lists(controller, lists),
        )

    def _take_lists(
        self,
        controller: TuiController,
        lists: tuple[tuple[str, ...], tuple[str, ...]] | None,
    ) -> None:
        if lists is not None:
            controller.apply_instance_lists_success(lists[0])
            # Another instance may have been chosen since it was asked.
            if controller is self._controller:
                self._category.offer((_NO_CATEGORY, *lists[0]))
        elif len(self._category.options) == 1:
            self._category.offer(("could not be read",))

    def notes(self) -> Sequence[Note]:
        palette = self.stage.palette
        if self._sending:
            return [("Adding…", palette.soft)]
        if self._mistake():
            return [(self._mistake(), palette.warning)]
        if self._report:
            return [(text, getattr(palette, ink)) for text, ink in self._report]
        if self._refusal:
            return [(self._refusal, palette.error)]
        if self._plan is None:
            if self._asked is None:
                return []
            batch = is_batch(self._asked.source)
            said = "Reading…" if batch else "Reading the library…"
            return [(said, palette.soft)]
        if self._is_unlisted():
            return [("The connection changed", palette.error)]
        if isinstance(self._plan, FreshImportPlan):
            return [(text, getattr(palette, ink)) for text, ink in self._counts]
        plan = self._plan.plan
        (source,) = plan.sources
        told = [(_name(source), palette.text)]
        if not plan.ready:
            return [*told, ("Already here", palette.warning)]
        where = "qBittorrent chooses the folder"
        if plan.save_path:
            room = self.note_width - 3
            where = f"In {tail_of(spelled(plan.save_path, end=True), room)}"
        return [*told, (_size(source), palette.soft), (where, palette.soft)]

    # -- adding it -------------------------------------------------------------

    @property
    def action(self) -> str:
        return "Try Again" if self.again else "Add"

    @property
    def again(self) -> bool:
        """Whether all there is to do is to read again."""
        return self._again or self._is_unlisted()

    @property
    def frozen(self) -> bool:
        return self._sending

    def ready(self) -> bool:
        if self._request() != self._asked:
            return False
        if self.again:
            return True
        plan = self._plan
        return plan is not None and self._is_current() and bool(plan.plan.ready)

    def confirm(self) -> None:
        if self.again:
            # Read again first: it may have been added after all.
            self._asked = None
            return
        request, plan = self._asked, self._plan
        assert request is not None and plan is not None
        self._sending = True
        if isinstance(plan, FreshImportPlan):
            sent = self._send_many(plan, request.source)
        else:
            sent = self._send_one(plan, request)
        if not sent:
            self._sending = False
            self._refuse("not added, another request is not over")

    def _send_one(self, plan: FreshAddPlan, request: _Request) -> bool:
        stage, controller = self.stage, self._controller
        tags, stopped = self._tag_names(), not self._starts.on
        return stage.run(
            lambda: controller.mutations.apply_add_plan(
                plan,
                category=request.category,
                save_path=request.folder,
                tags=tags,
                stopped=stopped,
                still_wanted=self._still_shown,
            ),
            lambda outcome, error: self._take_outcome(plan, outcome, error),
        )

    def _send_many(self, plan: FreshImportPlan, source: str) -> bool:
        stage, category = self.stage, self._chosen()
        folder = self._folder.value.strip() or None
        tags, stopped = self._tag_names(), not self._starts.on
        controller = self._controller
        return stage.run(
            lambda: controller.mutations.apply_import_plan(
                plan,
                category=category,
                save_path=folder,
                tags=tags,
                stopped=stopped,
                still_wanted=self._still_shown,
            ),
            lambda result, error: self._take_result(
                plan, source, stopped, result, error
            ),
        )

    def _take_outcome(
        self,
        plan: FreshAddPlan,
        outcome: AddOutcome | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        self.stage.refresh()
        (source,) = plan.plan.sources
        if outcome is not None and outcome.status != "failed":
            self._tell_added(_added(source, outcome))
            return
        said = None
        if error is not None:
            said = reason(error)
        elif outcome is not None:
            said = spelled(outcome.plain)
        self._not_added(_name(source), said)

    def _unsaved(self) -> str:
        """What the journal of changes could not keep of what was sent."""
        journal = self._controller.journal_failure
        return "" if journal is None else spelled(journal)

    def _tell_added(self, told: str) -> None:
        """Say that all was added, and close."""
        if unsaved := self._unsaved():
            self.stage.warn(f"{told}. {unsaved}")
        else:
            self.stage.tell(told)
        if self.stage.window is self:
            self.stage.close()

    def _take_result(
        self,
        plan: FreshImportPlan,
        source: str,
        stopped: bool,
        result: TorrentImportResult | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        self.stage.refresh()
        if result is None:
            said = None if error is None else self._explained(error)
            self._not_added(_file_name(source), said)
            return
        state = ", stopped" if stopped else ""
        pending = len(result.pending_hashes)
        if not result.failed and not pending:
            self._tell_added(f"Added {_many(plan.plan)}{state}")
            return
        shows, unsaved = self.stage.window is self, self._unsaved()
        added, asked = len(result.imported_hashes), len(plan.plan.ready)
        head = f"Added {added} of {asked} torrent{_s(asked)}{state}"
        unsent = sum(f.message == NOT_SENT_MESSAGE for f in result.failed)
        counts = (
            (len(result.failed) - unsent, "refused or unconfirmed"),
            (pending, "pending"),
            (unsent, "not sent"),
        )
        left = ", ".join(f"{count} {what}" for count, what in counts if count)
        if not shows:
            told = f"{head}, {left}"
            self.stage.warn(f"{told}. {unsaved}" if unsaved else told)
            return
        self._report = [(head, "text"), (left, "error")]
        why = next(
            (f.plain for f in result.failed if f.message != NOT_SENT_MESSAGE),
            "",
        )
        if why:
            self._report.append((_safe(why), "soft"))
        if unsaved:
            self.stage.warn(unsaved)
        # Nothing is sent again by itself: it is read again first.
        self._plan, self._again = None, True

    def _not_added(self, name: str, said: str | None) -> None:
        """Say it in the window, or in a notice once it is closed."""
        if self.stage.window is not self:
            self.stage.warn(f"{name}: {said or 'not added'}")
        else:
            self._refuse(said or "not added, the connection changed")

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
        self._follow_source()

    def press_key(self, key: str) -> bool:
        kept = super().press_key(key)
        self._follow_source()
        return kept


def _name(source: AddSource) -> str:
    return spelled(source.name or source.host or "A torrent without a name")


def _safe(text: str) -> str:
    """Text a file or the server wrote, free of keys and of controls."""
    return spelled(sanitize_tracker_text(text))


def _file_name(path: str) -> str:
    """The last part of a path or of an archive member."""
    return _safe(PurePosixPath(path).name)


def _many(plan: TorrentImportPlan) -> str:
    """What was added, one torrent by its name."""
    if len(plan.ready) != 1:
        return f"{len(plan.ready)} torrents"
    (only,) = plan.ready
    return _safe(_start(only.display_name or only.source_name)) or "1 torrent"


def _start(name: str) -> str:
    """The start of a giant name, taken before the cleaning, which takes
    seconds on one. Cut at a blank only: half a word may be half a key,
    which nothing would know as one."""
    if len(name) <= _NAME_LIMIT:
        return name
    return "".join(name[: _NAME_LIMIT + 1].rsplit(maxsplit=1)[:-1])


def _s(count: int) -> str:
    return "" if count == 1 else "s"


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


def is_batch(source: str) -> bool:
    """Whether a source, as `as_source` gives it, holds many torrents: a
    folder or a `.zip`, what `torrents import` takes."""
    single = is_link(source) or source.lower().endswith(".torrent")
    return bool(source) and not single


def as_source(text: str) -> str:
    """What `text` would add, as `torrents add` or `torrents import` takes
    it: empty when it does not look like a source. A file dropped on a
    terminal comes quoted, or with its spaces and its brackets escaped, and
    a folder without its last slash."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1].strip()
    elif not re.match(r"[a-z]:\\|\\\\", text, re.IGNORECASE):
        text = re.sub(r"\\(.)", r"\1", text)
    if text.lower().startswith(("magnet:?", "http://", "https://")):
        return text
    if text.lower().endswith((".torrent", ".zip")):
        return text
    folder = text.endswith("/") and len(text) > 2
    return text if folder or len(text) > 1 and is_absolute_path(text) else ""

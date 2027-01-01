"""What prepares a change and sends it to qBittorrent, independent of Textual.

A `collect_*` reads and plans, the `apply_*` of the same name reads again and
sends nothing its preview did not show. All of them block: worker threads
only.

Security boundary: `Mutations.build_bulk_plan` makes `"delete"` inexpressible
at runtime, since the import scan in `tests/test_tui_security.py` cannot see a
value passed at a call site. A delete has its own path, `collect_delete_plans`
then `apply_delete_plan`.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, assert_never, get_args

from qbit_core.errors import QbitConnectionError, require_non_blank
from qbit_core.features.shared_files import judge_delete_files
from qbit_core.features.torrent_import import (
    AddOutcome,
    TorrentAddPlan,
    TorrentImportPlan,
    TorrentImportResult,
    apply_torrent_add,
    apply_torrent_import,
    classify_torrent_import,
    parse_add_source,
    plan_torrent_add,
    read_torrent_import,
)
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    PartialDeleteError,
    TorrentBulkAction,
    apply_bulk_torrent_action,
    build_bulk_action_plan_from_snapshot,
    known_categories,
    read_torrent_items,
    with_category_moves,
)
from qbit_core.features.trackers import (
    PASSKEY_PLACEHOLDER,
    PasskeyReplacementPlan,
    TrackerAdditionPlan,
    TrackerRemovalPlan,
    TrackerReplacementPlan,
    apply_tracker_addition,
    apply_tracker_passkey_replacement,
    apply_tracker_removal,
    apply_tracker_replacement,
    compared_and_shown_host,
    fill_passkey_template,
    has_tracker_host,
    plan_passkey_rotation,
    plan_tracker_addition,
    plan_tracker_removal,
    plan_tracker_replacement,
)
from qbit_core.features.transfer import (
    read_transfer_settings,
    set_alternative_mode,
)
from qbit_core.features.undo import UndoPlan, apply_undo, plan_undo
from qbit_core.qbit.client import went_unanswered
from qbit_core.qbit.fields import get_field_as_string
from qbit_core.qbit.protocols import QbitClient
from qbit_core.shared.inspection import Inspection, select_and_inspect
from qbit_core.shared.selection import SelectionRequest, TorrentFilter
from qbit_ops.changes_store import (
    JournalEntry,
    foretold,
    instance_keys,
    mark_if_back,
    mark_undone,
    record_and_apply,
    refusal,
    reread,
)
from qbit_ops.tui.client_guard import AbandonedReadError, refused_write
from qbit_ops.tui.data import ChangesRead, read_changes

if TYPE_CHECKING:
    from qbit_ops.tui.state import TuiController

TuiBulkAction = Literal[
    "pause",
    "resume",
    "start",
    "reannounce",
    "category_set",
    "category_clear",
    "tag_add",
    "tag_remove",
    "throttle",
]
"""`TorrentBulkAction` minus `"delete"` -- everything the TUI may ever
request. Kept as a real `Literal`, not just a runtime set, so a call
site passing a `TorrentBulkAction`-typed value (which *does* include
`"delete"`) is a Pyright error before it is ever a `ValueError`.
"""

# Derived from `TuiBulkAction` itself, not re-listed, so the runtime
# guard in `build_bulk_plan` can never drift from the type it backs.
_TUI_BULK_ACTIONS: frozenset[TorrentBulkAction] = frozenset(
    get_args(TuiBulkAction)
)


@dataclass(frozen=True)
class FreshTorrentRead:
    """A complete `torrents_info` read taken for one preview.

    The only input a mutation plan is built from: the listing kept
    between refreshes may still hold a removed torrent or an old state.
    """

    torrents: Sequence[Any]
    client_identity: int


@dataclass(frozen=True)
class FreshAddPlan:
    """What adding one torrent would do, and the client it was read from."""

    plan: TorrentAddPlan
    client_identity: int


@dataclass(frozen=True)
class FreshImportPlan:
    """What a folder or a `.zip` would add, and the client it was compared
    with."""

    plan: TorrentImportPlan
    client_identity: int


@dataclass(frozen=True)
class TrackerChange:
    """A change asked of a tracker, as typed. Any text of it may hold a
    key: none is in its `repr`."""

    kind: Literal["replace", "add", "remove", "passkey"]
    tracker: str = field(repr=False)
    target: str = field(default="", repr=False)
    #: The new passkey, or the one a `{passkey}` target is filled with.
    passkey: str = field(default="", repr=False)
    old_passkey: str = field(default="", repr=False)


type TrackerPlan = (
    TrackerReplacementPlan
    | TrackerAdditionPlan
    | TrackerRemovalPlan
    | PasskeyReplacementPlan
)


@dataclass(frozen=True)
class FreshTrackerPlan:
    """What a tracker change would write, and the client it was read from."""

    plan: TrackerPlan = field(repr=False)
    client_identity: int
    #: Torrents a removal leaves with no tracker.
    bare: int = 0
    #: Other trackers that hold the old passkey too: a change asked from
    #: one tracker leaves them.
    elsewhere: int = 0
    #: What undo will not give back, as the commands say it.
    notes: tuple[str, ...] = field(default=(), repr=False)

    def says_the_same(self, other: FreshTrackerPlan) -> bool:
        """Whether both would write the same, to the same torrents."""
        return (self.plan.changes, self.bare) == (
            other.plan.changes,
            other.bare,
        )


#: Why a change which was undone is not planned again.
ALREADY_UNDONE = "Already undone."


@dataclass(frozen=True)
class FreshUndoPlan:
    """What undoing one change would put back, and the client it was read
    from."""

    entry: JournalEntry
    plan: UndoPlan
    client_identity: int


@dataclass(frozen=True)
class UndoOutcome:
    """What an undo sent, or `changed` when nothing was: the instance or
    the journal no longer read as previewed."""

    changed: bool = False
    warnings: tuple[str, ...] = ()
    #: The journal as it stands after the undo.
    changes: ChangesRead | None = None


@dataclass(frozen=True)
class TorrentRequest:
    """One change asked of the torrents aimed at."""

    action: TuiBulkAction
    hashes: tuple[str, ...]
    category: str | None = None
    tags: tuple[str, ...] = ()
    download_limit: int | None = None
    upload_limit: int | None = None
    #: A category the instance does not have is made first.
    create_category: bool = False


@dataclass(frozen=True)
class FreshActionPlans:
    """What some requests would change, and the client it was read from."""

    plans: tuple[BulkTorrentActionPlan, ...]
    client_identity: int

    def says_the_same(self, other: FreshActionPlans) -> bool:
        """Whether both would change the same, of the same torrents."""
        return [_said(plan) for plan in self.plans] == [
            _said(plan) for plan in other.plans
        ]


def _said(plan: BulkTorrentActionPlan) -> tuple[object, ...]:
    """All a preview says of `plan`, the size of the library aside."""
    return (
        plan.action,
        plan.changes,
        tuple((skip.hash, skip.reason) for skip in plan.skipped),
        plan.category,
        plan.tags,
        plan.download_limit,
        plan.upload_limit,
        plan.moves,
        plan.category_needs_creation,
    )


@dataclass(frozen=True)
class ActionOutcome:
    """What came of confirming a preview."""

    #: The preview as read again.
    fresh: FreshActionPlans
    #: It says something else than what was shown: nothing was sent.
    differs: bool = False
    sent: tuple[BulkTorrentActionPlan, ...] = ()
    #: What was to be sent and was not, a failed call included.
    left: tuple[BulkTorrentActionPlan, ...] = ()
    error: Exception | None = field(default=None, repr=False)
    #: The failed call may still be carried out.
    unanswered: bool = False
    #: Once all was sent, the journal's entry of the last plan, if it kept one.
    recorded: JournalEntry | None = None
    #: Every entry the journal kept of it, in the order sent, even when it
    #: stopped short.
    entries: tuple[JournalEntry, ...] = ()


#: What a delete takes: the torrents alone, their files too, or even the
#: files other torrents use.
type DeleteChoice = Literal["torrents", "files", "shared"]


@dataclass(frozen=True)
class FreshDeletePlans:
    """What each way of deleting some torrents would remove, and the
    client it was read from."""

    asked: tuple[str, ...]
    torrents_only: BulkTorrentActionPlan
    with_files: BulkTorrentActionPlan
    #: Shared files too, `None` while no file is kept.
    shared_too: BulkTorrentActionPlan | None
    client_identity: int

    @property
    def plans(self) -> tuple[BulkTorrentActionPlan, ...]:
        return (self.torrents_only,)

    def plan_for(self, choice: DeleteChoice) -> BulkTorrentActionPlan | None:
        if choice == "torrents":
            return self.torrents_only
        return self.with_files if choice == "files" else self.shared_too

    def says_the_same(self, other: FreshDeletePlans) -> bool:
        """Whether both would remove the same and keep the same files."""
        return _said_of_delete(self) == _said_of_delete(other)


def _said_of_delete(fresh: FreshDeletePlans) -> tuple[object, ...]:
    """All a delete preview says, the byte counts aside: those of a
    torrent still downloading never stand still."""
    plans = (fresh.with_files, fresh.shared_too)
    reports = tuple(plan.files for plan in plans if plan and plan.files)
    return (
        _said(fresh.torrents_only),
        tuple(
            (report.shared, report.freed_bytes is None) for report in reports
        ),
        tuple(report.freed_is_minimum for report in reports),
    )


@dataclass(frozen=True)
class DeleteOutcome:
    """What came of confirming a delete."""

    #: The preview as read again.
    fresh: FreshDeletePlans
    #: It, or the links of its files, says something else than what was
    #: shown: nothing was sent.
    differs: bool = False
    #: The plan as applied, `None` while nothing is known to be.
    applied: BulkTorrentActionPlan | None = None
    error: Exception | None = field(default=None, repr=False)
    #: The failed call may still be carried out.
    unanswered: bool = False


class Mutations:
    """Plan and send the changes of one instance.

    The controller lends its client, one call at a time, says which client
    that is, and is told what a change leaves to be read again.
    """

    def __init__(self, controller: TuiController) -> None:
        self._controller = controller

    def _refuse_unlisted(self, client_identity: int) -> None:
        """Refuse a preview read by another client than the one which listed
        what is on screen."""
        listed = self._controller.listed_client_identity
        if listed and client_identity != listed:
            raise QbitConnectionError("the connection changed")

    def record_and_apply(
        self,
        client: QbitClient,
        plan: Any,
        apply_fn: Callable[[], object],
        *,
        still_wanted: Callable[[], bool],
        warn: Callable[[str], None] | None = None,
        incomplete: Callable[[], bool] | None = None,
        unanswered: Callable[[], bool] | None = None,
        recorded: Callable[[JournalEntry], None] = lambda entry: None,
    ) -> bool:
        """`record_and_apply` for a change of the TUI. An internal error
        is asked about last, the journal's own reads done. One met later
        stops the writes still to come (`Haltable`), and the journal keeps
        what was sent."""
        sent = record_and_apply(
            client,
            plan,
            apply_fn,
            warn=warn or self._keep_journal_failure,
            incomplete=incomplete,
            unanswered=unanswered,
            still_wanted=self._controller.unless_halted(still_wanted),
            name=self._controller.name,
            recorded=recorded,
        )
        if not sent:
            self._controller.refuse_halted()
        return sent

    # -- bulk actions ---------------------------------------------------

    def collect_aim_read(
        self, *, still_wanted: Callable[[], bool] | None = None
    ) -> FreshTorrentRead:
        """Read the whole library for one preview. Blocking, no mutation.

        Raises unchanged, and without a request when `still_wanted` says
        no once its turn comes.
        """
        with self._controller.remote_operation(still_wanted) as client:
            return FreshTorrentRead(
                torrents=read_torrent_items(client),
                client_identity=self._controller.client_identity,
            )

    def add_category_moves(
        self,
        plan: BulkTorrentActionPlan,
        read: FreshTorrentRead,
        *,
        still_wanted: Callable[[], bool] | None = None,
    ) -> BulkTorrentActionPlan:
        """`plan` with the files a category action moves. Blocking, no
        mutation; no request for any other action.

        Raises as `collect_aim_read` does.
        """
        if plan.action not in ("category_set", "category_clear"):
            return plan
        with self._controller.remote_operation(still_wanted) as client:
            return with_category_moves(client, plan, read.torrents)

    def build_bulk_plan(
        self,
        action: TuiBulkAction,
        torrent_hashes: tuple[str, ...],
        *,
        read: FreshTorrentRead,
        category: str | None = None,
        tags: Sequence[str] = (),
        category_needs_creation: bool = False,
        download_limit: int | None = None,
        upload_limit: int | None = None,
    ) -> BulkTorrentActionPlan:
        """Build a frozen bulk-action plan from a fresh read -- pure.

        `torrent_hashes` must already be an immutable snapshot; this
        method never reads `TuiState.selected_hashes` itself, so a
        later selection change can't affect an already-built plan.
        Delegates all skip-reason logic to
        `build_bulk_action_plan_from_snapshot` (the same rule the CLI
        uses) against `read`, never against the listing kept between
        refreshes. The other keyword arguments are the value-action's input
        (`category_set`/`tag_add`/`tag_remove`/`throttle`); every other
        action ignores them.

        `action` is typed `TuiBulkAction`, not the wider
        `TorrentBulkAction` `build_bulk_action_plan_from_snapshot`
        itself accepts (the CLI's engine, which does reach `"delete"`)
        -- so passing `"delete"` here is a Pyright error at every real
        call site. The `_TUI_BULK_ACTIONS` check below is not
        redundant with that: nothing in Python enforces a parameter's
        static type at runtime, so a caller that defeats the checker
        (a `cast`, a future refactor that widens this parameter back)
        would otherwise reach `apply_bulk_torrent_action` ->
        `client.torrents_delete` with no further gate in between --
        the import-only scan in `tests/test_tui_security.py` cannot
        see it, since no import changes when the *value* passed here
        does.
        """
        if action not in _TUI_BULK_ACTIONS:
            raise ValueError(
                f"{action!r} is not a TUI-reachable bulk action -- the "
                "TUI never requests 'delete'."
            )
        return build_bulk_action_plan_from_snapshot(
            read.torrents,
            action,
            torrent_hashes,
            category=category,
            tags=tags,
            category_needs_creation=category_needs_creation,
            download_limit=download_limit,
            upload_limit=upload_limit,
        )

    def apply_bulk_plan(
        self,
        plan: BulkTorrentActionPlan,
        *,
        should_proceed: Callable[[], bool] | None = None,
        recorded: Callable[[JournalEntry], None] = lambda entry: None,
    ) -> bool:
        """Apply an already-frozen plan. Blocking I/O -- safe on a
        background worker thread, never the UI thread.

        Mutates exactly `plan.changes`; never rescans or re-reads
        `selected_hashes`. Returns whether the mutation was actually
        dispatched. `should_proceed` is checked *inside*
        `remote_operation()`, since a mutation can sit queued behind a
        blocked read for an unbounded time, and asked again right before
        the qBittorrent call, the journal's own reads done. When false:
        nothing is sent, and `False` signals a cancelled-before-dispatch
        outcome.

        Raises `ValueError`, before any call, for a plan whose action
        the TUI never builds (`delete`): the LOW-only boundary holds on
        APPLY too, not only on `build_bulk_plan`.
        """
        if plan.action not in _TUI_BULK_ACTIONS:
            raise ValueError(
                f"{plan.action!r} is not a TUI-reachable bulk action -- the "
                "TUI never applies 'delete'."
            )
        self._controller.refuse_halted()
        with self._controller.remote_operation() as client:
            if should_proceed is not None and not should_proceed():
                return False
            # Set first: a call failing halfway has still changed things.
            self._controller.library_owed = True
            self._controller.state.journal_failure = None
            return self.record_and_apply(
                client,
                plan,
                lambda: apply_bulk_torrent_action(client, plan),
                still_wanted=should_proceed or (lambda: True),
                recorded=recorded,
            )

    def collect_action_plans(
        self,
        requests: Sequence[TorrentRequest],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshActionPlans | None:
        """What `requests` would change, from the library as it is now.
        Blocking, no mutation. `None` once `still_wanted` says no."""
        try:
            read = self.collect_aim_read(still_wanted=still_wanted)
            declared: tuple[str, ...] = ()
            if any(one.create_category for one in requests):
                with self._controller.remote_operation(still_wanted) as client:
                    declared = known_categories(client)
            self._refuse_unlisted(read.client_identity)
            plans = tuple(
                self.add_category_moves(
                    self.build_bulk_plan(
                        one.action,
                        one.hashes,
                        read=read,
                        category=one.category,
                        tags=one.tags,
                        download_limit=one.download_limit,
                        upload_limit=one.upload_limit,
                        category_needs_creation=one.create_category
                        and one.category not in declared,
                    ),
                    read,
                    still_wanted=still_wanted,
                )
                for one in requests
            )
        except AbandonedReadError:
            return None
        return FreshActionPlans(plans, read.client_identity)

    def apply_action_plans(
        self,
        shown: FreshActionPlans,
        requests: Sequence[TorrentRequest],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> ActionOutcome | None:
        """Send what `shown` says, if a new read still says it. Blocking,
        worker threads only.

        `None`: nothing sent, `still_wanted` said no, or the preview, the
        listing on screen and this call do not share one client. Raises as
        the read does, with nothing sent.
        """
        self._controller.refuse_halted()

        def proceed() -> bool:
            return still_wanted() and (
                self._controller.client_identity
                == shown.client_identity
                == self._controller.listed_client_identity
            )

        fresh = self.collect_action_plans(requests, proceed)
        if fresh is None or not proceed():
            return None
        if not fresh.says_the_same(shown):
            return ActionOutcome(fresh, differs=True)
        wanted = tuple(plan for plan in fresh.plans if plan.changes)
        entries: list[JournalEntry] = []
        before = 0
        for number, plan in enumerate(wanted):
            try:
                before = len(entries)
                if not self.apply_bulk_plan(
                    plan, should_proceed=proceed, recorded=entries.append
                ):
                    if not number:
                        return None
                    return ActionOutcome(
                        fresh,
                        sent=wanted[:number],
                        left=wanted[number:],
                        entries=tuple(entries),
                    )
            except Exception as error:
                return ActionOutcome(
                    fresh,
                    sent=wanted[:number],
                    left=wanted[number:],
                    error=error,
                    unanswered=went_unanswered(error),
                    entries=tuple(entries),
                )
        last = entries[-1] if len(entries) > before else None
        return ActionOutcome(
            fresh, sent=wanted, recorded=last, entries=tuple(entries)
        )

    def _delete_plan(
        self, torrent_hashes: Sequence[str], *, read: FreshTorrentRead
    ) -> BulkTorrentActionPlan:
        """Pure, as `build_bulk_plan`. Only `apply_delete_plan` may send
        what comes of it."""
        return build_bulk_action_plan_from_snapshot(
            read.torrents, "delete", torrent_hashes
        )

    def collect_delete_plans(
        self,
        torrent_hashes: tuple[str, ...],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshDeletePlans | None:
        """What deleting `torrent_hashes` would remove, and which of their
        files stay. Blocking, no mutation. `None` once `still_wanted` says
        no, or the client that listed the library is replaced."""
        try:
            read = self.collect_aim_read(still_wanted=still_wanted)
            self._refuse_unlisted(read.client_identity)
            only = self._delete_plan(torrent_hashes, read=read)
            judged = [change.hash for change in only.changes]
            with self._controller.remote_operation(still_wanted) as client:
                if self._controller.client_identity != read.client_identity:
                    return None
                judge = partial(
                    judge_delete_files, client, read.torrents, judged
                )
                kept = judge()
                everything = (
                    judge(delete_shared_files=True) if kept.shared else None
                )
        except AbandonedReadError:
            return None
        with_files = replace(only, delete_files=True, files=kept)
        shared_too = None
        if everything is not None:
            shared_too = replace(
                with_files, delete_shared_files=True, files=everything
            )
        return FreshDeletePlans(
            torrent_hashes,
            only,
            with_files,
            shared_too,
            read.client_identity,
        )

    def apply_delete_plan(
        self,
        shown: FreshDeletePlans,
        choice: DeleteChoice,
        still_wanted: Callable[[], bool] = lambda: True,
        links_hold: Callable[[], bool] = lambda: True,
    ) -> DeleteOutcome | None:
        """Delete what `shown` says for `choice`, if a new read still says
        it and `links_hold`, asked last, says the same of the links of its
        files. Blocking, worker threads only; `None` as `apply_action_plans`.

        The one path of the TUI that sends a delete.
        """
        self._controller.refuse_halted()

        def proceed() -> bool:
            return still_wanted() and (
                self._controller.client_identity
                == shown.client_identity
                == self._controller.listed_client_identity
            )

        fresh = self.collect_delete_plans(shown.asked, proceed)
        if fresh is None or not proceed():
            return None
        if not fresh.says_the_same(shown):
            return DeleteOutcome(fresh, differs=True)
        plan = fresh.plan_for(choice)
        if plan is None or not plan.changes:
            return None
        if not links_hold():
            return DeleteOutcome(fresh, differs=True)
        applied: list[BulkTorrentActionPlan] = []
        try:
            with self._controller.remote_operation() as client:
                if not proceed():
                    return None

                def send() -> BulkTorrentActionPlan:
                    applied.append(apply_bulk_torrent_action(client, plan))
                    return applied[0]

                # Set first: a call failing halfway has still changed things.
                self._controller.library_owed = True
                self._controller.state.journal_failure = None
                if not self.record_and_apply(
                    client,
                    plan,
                    send,
                    still_wanted=proceed,
                ):
                    return None
        except Exception as error:
            # Refused before its first call, a delete removed nothing: the
            # refusal is all there is to say of it.
            if not isinstance(error, PartialDeleteError):
                error = refused_write(error)
            return DeleteOutcome(
                fresh, error=error, unanswered=went_unanswered(error)
            )
        return DeleteOutcome(fresh, applied=applied[0])

    def _keep_journal_failure(self, message: str) -> None:
        self._controller.state.journal_failure = message

    # -- adding a torrent -----------------------------------------------------

    def collect_add_plan(
        self, source: str, category: str | None, save_path: str | None
    ) -> FreshAddPlan:
        """What `source` would add, and where. Blocking, no mutation.

        Raises `TorrentImportError` on a bad source, before any request.
        """
        checked = parse_add_source(source)
        with self._controller.remote_operation() as client:
            plan = plan_torrent_add(
                client, (checked,), category=category, save_path=save_path
            )
            return FreshAddPlan(plan, self._controller.client_identity)

    def apply_add_plan(
        self,
        fresh: FreshAddPlan,
        *,
        category: str | None,
        save_path: str | None,
        tags: Sequence[str],
        stopped: bool,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> AddOutcome | None:
        """Send the one torrent of `fresh`, as `torrents add` does.
        Blocking, worker threads only.

        `None`, and nothing sent, once `still_wanted` says no, or when the
        plan, the listing on screen and this call do not share one client.
        """
        self._controller.refuse_halted()
        outcome: AddOutcome | None = None
        try:
            with self._controller.remote_operation(still_wanted) as client:
                if (
                    self._controller.client_identity != fresh.client_identity
                    or not self.lists_client_of(fresh)
                ):
                    return None

                def apply() -> AddOutcome:
                    nonlocal outcome
                    (outcome,) = apply_torrent_add(
                        client,
                        fresh.plan,
                        category=category,
                        save_path=save_path,
                        tags=tags,
                        stopped=stopped,
                    )
                    return outcome

                self._controller.state.journal_failure = None
                self.record_and_apply(
                    client,
                    fresh.plan,
                    apply,
                    incomplete=lambda: (
                        outcome is not None
                        and outcome.status in ("failed", "pending")
                    ),
                    still_wanted=still_wanted,
                )
                return outcome
        except AbandonedReadError:
            return None

    def collect_import_plan(
        self,
        source: str,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshImportPlan | None:
        """What the folder or `.zip` at `source` would add. Blocking, no
        mutation, the disk read before any request. `None` once
        `still_wanted` says no.

        Raises `TorrentImportError` on a source it refuses.
        """

        def between_files() -> None:
            if not still_wanted():
                raise AbandonedReadError

        try:
            read = read_torrent_import(
                Path(source), between_files=between_files
            )
            with self._controller.remote_operation(still_wanted) as client:
                plan = classify_torrent_import(client, read)
                return FreshImportPlan(plan, self._controller.client_identity)
        except AbandonedReadError:
            return None

    def apply_import_plan(
        self,
        fresh: FreshImportPlan,
        *,
        category: str | None,
        save_path: str | None,
        tags: Sequence[str],
        stopped: bool,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> TorrentImportResult | None:
        """Send what `fresh` holds, as `torrents import` does. Blocking,
        worker threads only.

        `None`, and nothing sent, once `still_wanted` says no, or when the
        plan, the listing on screen and this call do not share one client.
        It is asked again before each batch: the result says what was not
        sent.
        """
        self._controller.refuse_halted()
        result: TorrentImportResult | None = None
        try:
            with self._controller.remote_operation(still_wanted) as client:
                if (
                    self._controller.client_identity != fresh.client_identity
                    or not self.lists_client_of(fresh)
                ):
                    return None

                def apply() -> TorrentImportResult:
                    nonlocal result
                    result = apply_torrent_import(
                        client,
                        fresh.plan,
                        category=category,
                        save_path=save_path,
                        tags=tags,
                        paused=stopped,
                        still_wanted=self._controller.unless_halted(
                            still_wanted
                        ),
                    )
                    return result

                # Set first: a call failing halfway has still added things.
                self._controller.library_owed = True
                self._controller.state.journal_failure = None
                self.record_and_apply(
                    client,
                    fresh.plan,
                    apply,
                    incomplete=lambda: (
                        result is not None
                        and bool(result.failed or result.pending_hashes)
                    ),
                    still_wanted=still_wanted,
                )
                return result
        except AbandonedReadError:
            return None

    def lists_client_of(
        self,
        fresh: (
            FreshAddPlan | FreshImportPlan | FreshTrackerPlan | FreshUndoPlan
        ),
    ) -> bool:
        """Whether the listing on screen and `fresh` share one client."""
        return fresh.client_identity == self._controller.listed_client_identity

    # -- changing a tracker ---------------------------------------------------

    def collect_tracker_plan(
        self,
        change: TrackerChange,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshTrackerPlan | None:
        """What `change` would write, from the library as it is now.
        Blocking, no mutation. `None` once `still_wanted` says no.

        Raises as the planner does, on a change it refuses.
        """
        try:
            with self._controller.remote_operation(still_wanted) as client:
                fresh = self._tracker_plan(client, change)
        except AbandonedReadError:
            return None
        self._refuse_unlisted(fresh.client_identity)
        return fresh

    def _tracker_plan(
        self, client: QbitClient, change: TrackerChange
    ) -> FreshTrackerPlan:
        inspection = select_and_inspect(
            client, SelectionRequest(filters=TorrentFilter())
        )
        bare, elsewhere = 0, 0
        if change.kind == "passkey":
            everywhere = _plan_tracker_change(inspection, change)
            assert isinstance(everywhere, PasskeyReplacementPlan)
            hosts = {
                both[0]
                for one in everywhere.changes
                # An old address is removed where the new one is there.
                for url in (
                    *(old for old, _ in one.stale_urls),
                    *one.remove_urls,
                )
                if (both := compared_and_shown_host(url))
            }
            elsewhere = len(hosts - {change.tracker})
            inspection = _announcing_to(inspection, change.tracker)
        plan = _plan_tracker_change(inspection, change)
        if isinstance(plan, TrackerRemovalPlan):
            announced = {
                one.snapshot.hash: set(one.active_tracker_urls)
                for one in inspection.torrents
            }
            bare = sum(
                announced[one.hash] <= set(one.urls) for one in plan.changes
            )
        notes: tuple[str, ...] = ()
        if plan.changes:
            notes = foretold(plan)
        return FreshTrackerPlan(
            plan, self._controller.client_identity, bare, elsewhere, notes
        )

    def apply_tracker_plan(
        self,
        shown: FreshTrackerPlan,
        change: TrackerChange,
        still_wanted: Callable[[], bool] = lambda: True,
        recorded: Callable[[JournalEntry], None] = lambda entry: None,
    ) -> tuple[bool, FreshTrackerPlan] | None:
        """Write what `shown` says, if a new read still says it. Blocking,
        worker threads only.

        `(False, plan)`: nothing sent, `plan` is what would be written now.
        `None`: nothing sent, `still_wanted` said no, or the preview, the
        listing on screen and this call do not share one client.
        """
        self._controller.refuse_halted()
        try:
            with self._controller.remote_operation(still_wanted) as client:
                if not (
                    self._controller.client_identity
                    == shown.client_identity
                    == self._controller.listed_client_identity
                ):
                    return None
                fresh = self._tracker_plan(client, change)
                if not fresh.says_the_same(shown):
                    return False, fresh
                if not still_wanted():
                    return None
                # Set first: a change failing halfway has still changed
                # things.
                self._controller.library_owed = True
                self._controller.trackers_owed = True
                self._controller.state.journal_failure = None
                sent = self.record_and_apply(
                    client,
                    fresh.plan,
                    _tracker_apply(client, fresh.plan),
                    still_wanted=still_wanted,
                    recorded=recorded,
                )
                return (True, fresh) if sent else None
        except AbandonedReadError:
            return None

    # -- undoing a change -----------------------------------------------------

    def collect_undo_plan(self, entry: JournalEntry) -> FreshUndoPlan | str:
        """What undoing `entry` would put back now, or why it cannot be
        undone from this instance. Blocking, nothing sent: an entry with
        nothing left to put back is marked undone in the journal."""
        with self._controller.remote_operation() as client:
            current = reread(entry)
            reason = refusal(current, instance_keys(client))
            if reason is None and current.undone_at is not None:
                reason = ALREADY_UNDONE
            if reason is not None:
                return reason
            assert current.record is not None
            plan = plan_undo(client, current.record)
            # Not written, it is offered again: nothing more is lost.
            mark_if_back(current, plan, lambda _: None)
            return FreshUndoPlan(
                current, plan, self._controller.client_identity
            )

    def apply_undo_plan(
        self,
        fresh: FreshUndoPlan,
        *,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> UndoOutcome | None:
        """Put back what `fresh` shows. Blocking, worker threads only.

        `None`, and nothing sent, once `still_wanted` says no, or when the
        plan, the listing on screen and this call do not share one client.
        """
        self._controller.refuse_halted()
        entry, record = fresh.entry, fresh.entry.record
        assert record is not None
        warnings: list[str] = []
        try:
            with self._controller.remote_operation(still_wanted) as client:
                if (
                    self._controller.client_identity != fresh.client_identity
                    or not self.lists_client_of(fresh)
                ):
                    return None
                current = reread(entry)
                if (
                    current.record != record
                    or current.undone_at is not None
                    or plan_undo(client, record) != fresh.plan
                ):
                    return UndoOutcome(changed=True)
                # Set first: a call failing halfway has still changed things.
                self._controller.library_owed = True
                if any(
                    change.kind in ("run", "tracker")
                    for torrent in fresh.plan.changes
                    for change in torrent.changes
                ):
                    self._controller.trackers_owed = True
                # Asked again there: the reading took time.
                if not self.record_and_apply(
                    client,
                    fresh.plan,
                    partial(apply_undo, client, fresh.plan),
                    warn=warnings.append,
                    still_wanted=still_wanted,
                ):
                    return None
                mark_undone(
                    entry,
                    warnings.append,
                    some_left=bool(fresh.plan.left or fresh.plan.gone),
                )
                return UndoOutcome(
                    warnings=tuple(warnings),
                    changes=ChangesRead(
                        time.time(), read_changes(instance_keys(client))
                    ),
                )
        except AbandonedReadError:
            return None

    # -- the alternative limits ------------------------------------------------

    def switch_alternative_limits(
        self, enabled: bool, still_wanted: Callable[[], bool] | None = None
    ) -> bool | None:
        """Ask for the alternative limits on or off, and return the mode
        read back afterwards. Worker threads only. `None`: nothing was
        sent."""
        self._controller.refuse_halted()

        def wanted() -> bool:
            if still_wanted is not None and not still_wanted():
                raise AbandonedReadError
            self._controller.refuse_halted()
            return True

        try:
            with self._controller.remote_operation(still_wanted) as client:
                # A limit change reaches no delta at once.
                self._controller.library_owed = True
                set_alternative_mode(client, enabled, still_wanted=wanted)
                return read_transfer_settings(client).alternative_mode
        except AbandonedReadError:
            return None


def _announcing_to(inspection: Inspection, host: str) -> Inspection:
    """`inspection` with the addresses of the tracker `host` only, so that
    a plan made from it writes no other."""
    return replace(
        inspection,
        torrents=tuple(
            replace(
                one,
                raw_trackers=tuple(
                    entry
                    for entry in one.raw_trackers
                    if has_tracker_host(
                        [get_field_as_string(entry, "url")], host
                    )
                ),
            )
            for one in inspection.torrents
        ),
    )


def _plan_tracker_change(
    inspection: Inspection, change: TrackerChange
) -> TrackerPlan:
    """The command's own plan for `change`."""
    if change.kind == "remove":
        return plan_tracker_removal(inspection, change.tracker)
    if change.kind == "passkey":
        return plan_passkey_rotation(
            inspection, change.old_passkey, change.passkey
        )
    target, templated = change.target, PASSKEY_PLACEHOLDER in change.target
    if templated:
        passkey = require_non_blank(
            change.passkey, field_name="the target passkey"
        )
        target = fill_passkey_template(target, passkey)
    if change.kind == "add":
        return plan_tracker_addition(inspection, change.tracker, target)
    return plan_tracker_replacement(
        inspection, change.tracker, target, target_templated=templated
    )


def _tracker_apply(client: QbitClient, plan: TrackerPlan) -> Callable[[], None]:
    """How `plan` is written."""
    match plan:
        case TrackerReplacementPlan():
            return partial(_counted, apply_tracker_replacement, client, plan)
        case TrackerAdditionPlan():
            return partial(_counted, apply_tracker_addition, client, plan)
        case TrackerRemovalPlan():
            return partial(_counted, apply_tracker_removal, client, plan)
        case PasskeyReplacementPlan():
            # Its own failure says how far it went.
            return partial(apply_tracker_passkey_replacement, client, plan)
    assert_never(plan)


def _counted[
    Plan: (TrackerReplacementPlan, TrackerAdditionPlan, TrackerRemovalPlan)
](
    apply: Callable[[QbitClient, Plan], None],
    client: QbitClient,
    plan: Plan,
) -> None:
    """Write `plan` one torrent at a time, so a failure says how many are
    done."""
    for done, change in enumerate(plan.changes):
        try:
            apply(client, replace(plan, changes=(change,)))
        except RuntimeError as error:
            total = len(plan.changes)
            said = f"{done} of {total} torrent(s) done before this one."
            # The same cause: it tells whether the call may still be done.
            raise RuntimeError(f"{said} {error}") from error.__cause__

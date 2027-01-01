"""The question before a delete: what goes, what stays on disk, and what
it frees. Nothing is chosen until the user chooses."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import replace
from functools import partial
from operator import is_
from typing import Literal

from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkState,
    reread_links,
)
from qbit_core.features.shared_files import DeleteFilesReport, SharedReason
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    PartialDeleteError,
)
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled, torrent_name
from qbit_ops.tui.canvas.pages.history_data import Said
from qbit_ops.tui.canvas.stage import MOVING, Stage, reason
from qbit_ops.tui.canvas.strokes import figure
from qbit_ops.tui.canvas.window import (
    Window,
    draw_box,
    highlight,
)
from qbit_ops.tui.canvas.windows.change import (
    UNCONFIRMED,
    Grouped,
    Part,
    Parts,
    Rank,
    Ranked,
    Replies,
    Sending,
    Target,
    by_rank,
    choosing_hints,
    failure_line,
    left_out,
    missed,
    named,
    not_recorded,
    note_rows,
    stepped,
    troubles,
    unsent,
)
from qbit_ops.tui.mutations import DeleteChoice, DeleteOutcome, FreshDeletePlans
from qbit_ops.tui.state import TuiController

#: Names listed before the others are only counted.
_NAMES = 4


def _listed(total: int, room: int) -> int:
    """How many of `total` torrents are named in `room` lines, one of them
    for those only counted. One is always named."""
    named_first = min(total, _NAMES)
    if room >= named_first + (total > named_first):
        return named_first
    return max(1, room - 1)


class _LinkCheck:
    """The links read once more as a delete is confirmed: once, before the
    first instance is sent anything, for what one removes changes the links
    of the next."""

    def __init__(
        self,
        read: Callable[[], HardlinkScan | None],
        stands: Callable[[HardlinkScan], bool],
    ) -> None:
        self._read, self._stands = read, stands
        #: `None` until asked.
        self.passed: bool | None = None
        self.found: HardlinkScan | None = None

    def __call__(self) -> bool:
        if self.passed is None:
            self.found = self._read()
            self.passed = self.found is not None and self._stands(self.found)
        return self.passed


class _Unlinking:
    """A delete of files makes what was read of the links untrue: it is
    dropped as the delete leaves, and read again once the delete is over."""

    _stage: Stage
    _choice: DeleteChoice
    _asking: DeleteWindow
    _unlinking = False
    #: What holds the delete to the figure shown, when links lowered it.
    _check: _LinkCheck | None = None

    def _links_hold(self) -> bool:
        return self._check is None or self._check()

    def _leaving(self) -> None:
        self._unlinking = self._choice != "torrents"
        if self._unlinking:
            self._stage.forget_links()

    def _files_gone(self) -> None:
        if not self._unlinking:
            return
        self._unlinking = False
        check = self._check
        if check is not None and check.passed is False:
            # The check stopped it: nothing was sent.
            if check.found is not None:
                self._stage.keep_links(check.found)
                self._asking.show_reread(check.found)
                return
            self._asking.lose_links()
        self._stage.read_links()


class Deletion(_Unlinking, Sending[str, FreshDeletePlans, DeleteOutcome]):
    """The delete a window asks of some torrents."""

    #: What goes does not come back.
    armed_after = 1.0

    def __init__(self, window: DeleteWindow) -> None:
        super().__init__(window, self._hashes)
        self._asking = window
        self._forget = window.target.forget
        #: What was last chosen and confirmed.
        self._choice: DeleteChoice = "torrents"
        #: The links its figures counted then, for what is said after.
        self._counted: HardlinkScan | None = None

    def _hashes(self) -> tuple[str, ...]:
        return self._asking.target.hashes

    def _displayed(self) -> object:
        """Another choice under the cursor, or another figure, is read again
        too."""
        shown = super()._displayed()
        if shown is None:
            return None
        return shown, self._asking.cursor, self._asking._links()

    def send(self, choice: DeleteChoice) -> None:
        if not self.sending:
            self._choice, self._counted = choice, self._asking._links()
            self._check = self._asking._link_check(choice)
            self.confirm()
            # The request could not start: nothing left.
            if not self.sending:
                self._files_gone()

    def _take_outcome(
        self,
        outcome: DeleteOutcome | None,
        error: Exception | None,
        instance: str,
    ) -> None:
        # Whatever the answer, or none: files may be gone.
        self._files_gone()
        super()._take_outcome(outcome, error, instance)

    def _collect(self, asked: tuple[str, ...]) -> FreshDeletePlans | None:
        controller = self._stage.controller
        return controller.mutations.collect_delete_plans(asked, self._wanted)

    def _sender(
        self, shown: FreshDeletePlans, asked: tuple[str, ...]
    ) -> Callable[[], DeleteOutcome | None]:
        controller, choice = self._stage.controller, self._choice
        return lambda: controller.mutations.apply_delete_plan(
            shown, choice, self._wanted, self._links_hold
        )

    def _sent(self, outcome: DeleteOutcome, instance: str) -> None:
        sent_to = f" on {instance}" if self.lost and instance else ""
        if outcome.error is not None:
            said, removed = _stopped(outcome)
            self._forget(removed)
            self._asking.target = self._asking.target.without(removed)
            if sent_to:
                said = f"{said} Sent to {instance}."
            self._fail(said)
            # Read again: what is left can be chosen again.
            self._asked = None
            return
        plan = outcome.applied
        assert plan is not None
        self._forget([one.hash for one in plan.changes])
        self._tell(f"{_deleted([('', plan)], self._counted)}{sent_to}")


class GroupedDeletion(
    _Unlinking, Grouped[str, FreshDeletePlans, DeleteOutcome]
):
    """`Deletion`, over several instances: shared files and freed space
    are judged within each."""

    armed_after = Deletion.armed_after

    def __init__(self, window: DeleteWindow) -> None:
        # `Grouped` asks for the target as it is built.
        self._asking = window
        super().__init__(window, self._aimed_keys, self._aimed_at)
        self._choice: DeleteChoice = "torrents"
        self._counted: HardlinkScan | None = None

    def _aimed_keys(self) -> tuple[str, ...]:
        return self._asking.target.keys

    def _aimed_at(self) -> Target:
        return self._asking.target

    def _displayed(self) -> object:
        shown = super()._displayed()
        if shown is None:
            return None
        return shown, self._asking.cursor, self._asking._links()

    def send(self, choice: DeleteChoice) -> None:
        if not self.sending:
            self._choice, self._counted = choice, self._asking._links()
            self._check = self._asking._link_check(choice)
            self.confirm()
            if not self.sending:
                self._files_gone()

    def _take_outcome(
        self,
        outcome: Replies[str, FreshDeletePlans, DeleteOutcome] | None,
        error: Exception | None,
        instance: str,
    ) -> None:
        self._files_gone()
        super()._take_outcome(outcome, error, instance)

    def _share(
        self,
        asked: tuple[str, ...],
        torrents: tuple[TorrentSnapshot, ...],
    ) -> tuple[str, ...]:
        return tuple(torrent.hash for torrent in torrents)

    def _read_one(
        self, controller: TuiController, asked: tuple[str, ...]
    ) -> FreshDeletePlans | None:
        return controller.mutations.collect_delete_plans(asked, self._wanted)

    def _send_share(
        self, controller: TuiController, part: Part[str, FreshDeletePlans]
    ) -> DeleteOutcome | None:
        assert part.fresh is not None
        choice = self._choice
        # Where nothing is shared, deleting the files deletes all of them.
        if choice == "shared" and part.fresh.shared_too is None:
            choice = "files"
        return controller.mutations.apply_delete_plan(
            part.fresh, choice, self._wanted, self._links_hold
        )

    def _sent(
        self,
        outcome: Replies[str, FreshDeletePlans, DeleteOutcome],
        instance: str,
    ) -> None:
        lines: list[Said] = []
        unrecorded: list[Said] = []
        applied: list[tuple[str, BulkTorrentActionPlan]] = []
        gone: list[str] = []
        short = False
        # Set once one instance did not delete all it was sent: a figure
        # the window showed for all of them is then no longer theirs.
        partly = any(
            reply.part.unread
            or unsent(reply)
            or (reply.outcome is not None and reply.outcome.error)
            for reply in outcome.replies
        )
        for reply in outcome.replies:
            member = reply.part.member
            name = spelled(member.name)
            sent = reply.outcome
            if reply.part.unread:
                short = True
                lines.append(missed(name, reply.part.unread))
                continue
            said, removed, failed = "", [], True
            why = unsent(reply)
            if why:
                said = why
            elif sent is None:
                continue
            elif sent.error is not None:
                said, removed = _stopped(sent)
            else:
                assert sent.applied is not None
                mine = member.name, sent.applied
                applied.append(mine)
                line = _deleted([mine], self._counted, whole=not partly)
                said, failed = f"{line}.", False
                removed = [one.hash for one in sent.applied.changes]
            short = short or failed
            on = name if failed else ""
            lines.append(Said(f"On {name}: {said}", failed, on=on))
            gone.extend(together.key(member.name, one) for one in removed)
            journal = member.controller.journal_failure
            # One sent nothing keeps what an earlier change left there.
            if journal and sent is not None and not sent.differs:
                unrecorded.append(not_recorded(name, spelled(journal)))
        self._asking.target.forget(gone)
        if short:
            self._asking.target = self._asking.target.without(gone)
            self._fail([*lines, *unrecorded])
            # Read again: what is left can be chosen again.
            self._asked = None
            return
        said = " ".join(line.text for line in unrecorded)
        self._tell(_deleted(applied, self._counted), unrecorded=said)


def _stopped(outcome: DeleteOutcome) -> tuple[str, list[str]]:
    """What to say of a delete which stopped, and what it had removed."""
    error = outcome.error
    assert error is not None
    if isinstance(error, PartialDeleteError):
        why = "qBittorrent did not answer"
        if not outcome.unanswered:
            why = reason(error)
            cause = error.__cause__
            if isinstance(cause, Exception):
                why = reason(cause)
        rest = (
            f"Not removed: {named(error.refused)}"
            if error.refused
            else f"Not confirmed for {named(error.unconfirmed)}"
        )
        said = (
            f"Removed {named(error.removed)}, files kept. {rest}: "
            f"{why.rstrip('.')}. Nothing was sent again."
        )
        return said, [one.hash for one in error.removed]
    if outcome.unanswered:
        return UNCONFIRMED, []
    return failure_line(error), []


def _deleted(
    sent: Sequence[tuple[str, BulkTorrentActionPlan]],
    counted_links: HardlinkScan | None,
    *,
    whole: bool = True,
) -> str:
    """What the delete of these plans did, each after its instance, with the
    figure the window showed. Unless `whole`, some of what it counted was not
    deleted: a figure the links lowered is then not said."""
    plans = [plan for _, plan in sent]
    said = f"Deleted {named([one for p in plans for one in p.changes])}"
    reports = [(plan, plan.files) for plan in plans if plan.files is not None]
    if not reports:
        return f"{said}, files kept"
    report = _summed([report for _, report in reports])
    gone = [key for one in sent for key in _gone(*one)]
    past = _past(report, counted_links, gone)
    freed = past.freed_bytes if whole or past == report else None
    if freed is None:
        said = f"{said}, freed space unknown"
    elif freed == 0 and not report.freed_is_minimum:
        said = f"{said}, nothing freed"
    else:
        least = "at least " if report.freed_is_minimum else ""
        said = f"{said}, {least}{format_bytes(freed)} freed"
    if any(
        files.shared and not plan.delete_shared_files for plan, files in reports
    ):
        said = f"{said}, shared files kept"
    return said


def _summed(reports: Sequence[DeleteFilesReport]) -> DeleteFilesReport:
    """The reports of several instances as one, unknown if one is."""
    freed = [report.freed_bytes for report in reports]
    known = [one for one in freed if one is not None]
    return DeleteFilesReport(
        shared=tuple(entry for r in reports for entry in r.shared),
        freed_bytes=sum(known) if len(known) == len(freed) else None,
        freed_is_minimum=any(r.freed_is_minimum for r in reports),
        pathless=tuple(ref for r in reports for ref in r.pathless),
        read_limit_reached=any(r.read_limit_reached for r in reports),
    )


def _said_of(
    shown: FreshDeletePlans | Parts[str, FreshDeletePlans] | None,
) -> Iterable[
    tuple[str, Sequence[BulkTorrentActionPlan], DeleteFilesReport | None]
]:
    """What the preview says of each instance read: what its lines start
    with, its plan, and what deleting its files would keep."""
    if shown is None:
        return
    if not isinstance(shown, Parts):
        yield "", shown.plans, shown.with_files.files
        return
    for part in shown.parts:
        fresh = part.fresh
        if fresh is not None:
            start = f"On {spelled(part.member.name)}: "
            yield start, fresh.plans, fresh.with_files.files


def _previews(
    shown: FreshDeletePlans | Parts[str, FreshDeletePlans] | None,
) -> list[FreshDeletePlans]:
    """The preview of each instance read."""
    if shown is None:
        return []
    if isinstance(shown, Parts):
        return [part.fresh for part in shown.parts if part.fresh is not None]
    return [shown]


def _removed(
    shown: FreshDeletePlans | Parts[str, FreshDeletePlans] | None,
    shared: bool,
) -> Iterable[tuple[str, str]]:
    """The instance and lowercase hash of each torrent whose files go, as
    `judge_delete_files` settled it; with `shared`, shared files go too."""
    if isinstance(shown, Parts):
        read = [(part.member.name, part.fresh) for part in shown.parts]
    else:
        read = [("", shown)]
    for instance, fresh in read:
        if fresh is None:
            continue
        everything = fresh.shared_too if shared else None
        yield from _gone(instance, everything or fresh.with_files)


def _gone(
    instance: str, plan: BulkTorrentActionPlan
) -> Iterable[tuple[str, str]]:
    """The instance and lowercase hash of each torrent of `plan` whose files
    go with it."""
    kept: set[str] = set()
    if plan.files is not None and not plan.delete_shared_files:
        kept = {entry.hash.lower() for entry in plan.files.shared}
    for change in plan.changes:
        if change.hash.lower() not in kept:
            yield instance, change.hash.lower()


def _report(
    shown: FreshDeletePlans | Parts[str, FreshDeletePlans] | None,
    shared: bool,
) -> DeleteFilesReport:
    """What deleting the files of `shown` removes and keeps, over its
    instances; with `shared`, shared files go too."""
    reports = []
    for one in _previews(shown):
        plan = (one.shared_too if shared else None) or one.with_files
        if plan.files:
            reports.append(plan.files)
    return _summed(reports)


def _only_a_floor(
    scan: HardlinkScan,
    shown: FreshDeletePlans | Parts[str, FreshDeletePlans] | None,
) -> bool:
    """Whether the links of one of the deletes on offer leave no figure."""
    for shared in (False, True):
        gone = list(_removed(shown, shared))
        report = _report(shown, shared)
        if scan.only_a_floor(gone) or report.disproved_by(
            scan.freed_bytes(gone)
        ):
            return True
    return False


def _past(
    report: DeleteFilesReport,
    scan: HardlinkScan | None,
    gone: Iterable[tuple[str, str]],
) -> DeleteFilesReport:
    """`report`, its figure no higher than what the files of `gone` give
    back: a file with a link elsewhere gives none."""
    if scan is None or report.freed_bytes is None:
        return report
    freed = scan.freed_bytes(gone)
    if freed is None:
        return report
    return replace(report, freed_bytes=min(report.freed_bytes, freed))


def _frees(report: DeleteFilesReport) -> str:
    freed = report.freed_bytes
    if freed is None:
        return "Frees an unknown amount"
    if freed == 0 and not report.freed_is_minimum:
        return "Frees nothing"
    least = "at least " if report.freed_is_minimum else ""
    return f"Frees {least}{format_bytes(freed)}"


def _proven(report: DeleteFilesReport) -> bool:
    """Whether every file kept is one another torrent is seen to use."""
    return all(
        entry.reason is SharedReason.SHARED and entry.used_by
        for entry in report.shared
    )


def _frees_keeping(report: DeleteFilesReport) -> str:
    if not report.shared:
        return _frees(report)
    if report.freed_bytes == 0 and not report.freed_is_minimum:
        word = "shared" if _proven(report) else "kept"
        return f"Frees nothing: the files are {word}"
    return f"{_frees(report)}, keeps shared files"


def _frees_breaking(report: DeleteFilesReport, width: int) -> str:
    """In `width` cells: the name gives way before the count of the others."""
    users = {
        ref.hash: ref.name for entry in report.shared for ref in entry.used_by
    }
    breaks = "breaks" if _proven(report) else "may break"
    if not users:
        return f"{_frees(report)}, {breaks} other torrents"
    more = len(users) - 1
    more += max(entry.used_by_unnamed for entry in report.shared)
    others = f" and {counted(more)} more" if more else ""
    said = f"{_frees(report)}, {breaks} "
    room = max(8, width - len(said) - len(others))
    first = clipped(torrent_name(next(iter(users.values()))), room)
    return f"{said}{first}{others}"


def _kept_lines(report: DeleteFilesReport) -> list[str]:
    """What the choices do not say: the files kept without being seen
    shared, and what could not be read."""
    unproven = sum(
        entry.reason is not SharedReason.SHARED for entry in report.shared
    )
    lines = []
    if unproven:
        lines.append(f"Files kept for {counted(unproven)}: not proven unused.")
    if report.pathless:
        count = counted(len(report.pathless))
        lines.append(f"No reliable path for {count} elsewhere.")
    if report.read_limit_reached:
        lines.append("Not every file list could be read.")
    return lines


#: What the box of choices offers: a delete, or to read again.
type _Choice = DeleteChoice | Literal["again"]


class DeleteWindow(Window):
    width = 58

    def __init__(self, stage: Stage, target: Target) -> None:
        super().__init__(stage)
        self.target = target
        self.change = GroupedDeletion(self) if target.owners else Deletion(self)
        #: Under the cursor: a delete, another read, `cancel`, or nothing yet.
        self.cursor: _Choice | Literal["cancel"] | None = None
        #: The preview it was put there on.
        self._chosen_on: object = None
        #: The read and the torrents whose links were asked again, the
        #: answer, and whether it came.
        self._asked_links: tuple[HardlinkScan, tuple[str, ...]] | None = None
        self._reread: HardlinkScan | None = None
        self._answered = False
        #: Set once they could not be read as a delete was confirmed: the
        #: figures then count no link, and the next confirmation sends.
        self._links_failed = False
        #: What was last judged to hold only a floor, and the verdict.
        self._judged: tuple[object, ...] = (None, None)
        self._floor = False
        #: The links last looked at for these torrents, and whether they
        #: hold every one.
        self._looked: tuple[object, ...] = (None, None)
        self._covers = False

    def lit(self) -> Collection[int]:
        return self.target.on_screen()

    def advance(self) -> None:
        self.change.advance()
        shown = self.change.shown
        if shown is not self._chosen_on:
            # What is shown next is chosen anew.
            self._chosen_on = shown
            self.cursor = "cancel" if self.cursor == "cancel" else None
        self._read_links_of_chosen()

    def pace(self) -> float:
        if self.change.reading or self.change.sending:
            return MOVING
        return super().pace()

    # -- what the window says ------------------------------------------------

    def _unread(self) -> dict[str, str]:
        """Why each instance not read was not, by its name."""
        shown = self.change.shown
        if not isinstance(shown, Parts):
            return {}
        return {
            part.member.name: part.unread for part in shown.parts if part.unread
        }

    def _going(self) -> Target:
        """The torrents a confirmation can delete: an instance which was not
        read keeps its own, as its row says."""
        lost = self._unread()
        if not lost:
            return self.target
        owned = zip(self.target.owners, self.target.keys, strict=True)
        return self.target.without(
            [key for owner, key in owned if owner.name in lost]
        )

    def _covering(self) -> HardlinkScan | None:
        """What was read of the links, once every torrent chosen is in it."""
        scan = self.stage.links
        if scan is None or self._links_failed:
            return None
        looked = scan, self.target
        if not all(map(is_, looked, self._looked)):
            self._looked = looked
            links = (
                scan.torrents.get((instance, torrent_hash.lower()))
                for instance, torrent_hash in map(
                    together.split, self.target.keys
                )
            )
            self._covers = all(
                found is not None and found.state is not LinkState.UNKNOWN
                for found in links
            )
        return scan if self._covers else None

    def _asked_of(self, scan: HardlinkScan) -> bool:
        asked = self._asked_links
        return (
            asked is not None
            and asked[0] is scan
            and asked[1] == self.target.keys
        )

    def _read_links_of_chosen(self) -> None:
        """Ask the links of the torrents chosen as they are now: what a page
        read may be old."""
        scan = self._covering()
        if scan is None or self._asked_of(scan):
            return
        asked = scan, self.target.keys
        self._asked_links, self._reread, self._answered = asked, None, False
        if not self.stage.recount(
            self._rereader(scan), partial(self._take_links, asked)
        ):
            self._asked_links = None

    def _rereader(
        self, scan: HardlinkScan
    ) -> Callable[[], HardlinkScan | None]:
        """What reads the links of the torrents chosen again, off the thread
        which draws."""
        members = (
            [member for member, _ in self.target.shares]
            if self.target.owners
            else [together.Member("", self.stage.controller)]
        )
        listed = {
            member.name: member.controller.listed_torrents for member in members
        }
        chosen = [together.split(name) for name in self.target.keys]
        return partial(reread_links, scan.since_moved(listed), chosen)

    def _link_check(self, choice: DeleteChoice) -> _LinkCheck | None:
        """What holds `choice` to the figure shown, when the links read
        lowered it or could have: `None` when no link is counted."""
        counted, shown = self._links(), self.change.shown
        if choice == "torrents" or counted is None:
            return None
        shared = choice == "shared"
        report = _report(shown, shared)
        gone = list(_removed(shown, shared))
        announced = _past(report, counted, gone).freed_bytes

        def stands(found: HardlinkScan) -> bool:
            return (
                not _only_a_floor(found, shown)
                and _past(report, found, gone).freed_bytes == announced
            )

        return _LinkCheck(self._rereader(counted), stands)

    def show_reread(self, scan: HardlinkScan) -> None:
        """Show what a delete which sent nothing has just read, without
        reading it again."""
        self._asked_links = scan, self.target.keys
        self._reread, self._answered = scan, True

    def lose_links(self) -> None:
        """Count no link for this question any more."""
        self._links_failed = True

    def _take_links(
        self,
        asked: tuple[HardlinkScan, tuple[str, ...]],
        fresh: HardlinkScan | None,
        error: Exception | None,
    ) -> None:
        if asked is self._asked_links:
            self._reread, self._answered = fresh, True

    @property
    def _rereading(self) -> bool:
        """Whether a figure may still change: nothing is confirmed before."""
        scan = self._covering()
        return scan is not None and not (
            self._asked_of(scan) and self._answered
        )

    def _links(self) -> HardlinkScan | None:
        """The links of the torrents chosen, read again for this question,
        when what they take off its figures holds. While a delete is sent,
        those it was confirmed with."""
        if self.change.sending:
            return self.change._counted
        scan, shown = self._covering(), self.change.shown
        fresh = self._reread
        if scan is None or fresh is None or shown is None:
            return None
        if not self._asked_of(scan):
            return None
        judged = fresh, shown
        if not all(map(is_, judged, self._judged)):
            self._judged = judged
            self._floor = _only_a_floor(fresh, shown)
        return None if self._floor else fresh

    def _past_links(
        self, report: DeleteFilesReport, *, shared: bool = False
    ) -> DeleteFilesReport:
        """`report` past the links of the files it removes."""
        removed = _removed(self.change.shown, shared)
        return _past(report, self._links(), removed)

    def choices(self) -> list[tuple[_Choice, str, str]]:
        """Each delete on offer, or another read: its name and what it
        does."""
        if self.change.again:
            return [("again", "Try Again", "Nothing is deleted")]
        read = _previews(self.change.shown)
        if not any(one.torrents_only.changes for one in read):
            return []
        kind = "Torrent" if len(self._going().torrents) == 1 else "Torrents"
        offered: list[tuple[_Choice, str, str]] = [
            ("torrents", f"Delete {kind} Only", "The files stay on disk")
        ]
        report = _report(self.change.shown, False)
        files = _frees_keeping(self._past_links(report))
        offered.append(("files", f"Delete {kind} and Files", files))
        if any(one.shared_too for one in read):
            everything = _report(self.change.shown, True)
            offered.append(
                (
                    "shared",
                    "Delete Shared Files Too",
                    # What a line of the box of choices holds.
                    _frees_breaking(
                        self._past_links(everything, shared=True),
                        self.width - 8,
                    ),
                )
            )
        return offered

    def lines(self) -> Sequence[Ranked]:
        """What stands in the way, then what is not part of it and what
        stays, each after its rank."""
        palette, change = self.stage.palette, self.change
        said = troubles(change, palette, self.width - 10)
        going = self._going()
        unshown = (going if going.torrents else self.target).hidden
        if unshown:
            hidden = f"{counted(unshown)} of them not shown here."
            said.append(Ranked(Rank.STANDS, hidden, palette.warning))
        if change.sending:
            said.append(Ranked(Rank.STANDS, "Sending…", palette.soft))
        shown = change.shown
        for start, plans, report in _said_of(shown):
            for plan in plans:
                if not plan.changes:
                    nothing = f"{start}Nothing to delete."
                    said.append(
                        Ranked(Rank.NOTHING, nothing, palette.text, start)
                    )
                # A delete leaves out what has gone since it was asked.
                said.extend(
                    Ranked(Rank.BESIDES, f"{start}{line}", palette.soft, start)
                    for line in left_out(plan)
                )
            if report is not None:
                said.extend(
                    Ranked(Rank.KEPT, f"{start}{line}", palette.warning, start)
                    for line in _kept_lines(report)
                )
        if shown is None and change.reading:
            reading = "Reading the library…"
            said.append(Ranked(Rank.STANDS, reading, palette.soft))
        return said

    # -- the image -----------------------------------------------------------

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.change.drawn()
        top, palette, inner = y, frame.palette, width - 4
        going = self._going()
        # While none was read, the question stays the one asked.
        asked = going if going.torrents else self.target
        torrents = asked.torrents
        names = self._first_names(asked)
        question = f"Delete {counted(len(torrents))} torrents?"
        if len(torrents) == 1:
            question = f"Delete {clipped(names[0], 40)}?"
        y = self.title(frame, x, y, width, clipped(question, width - 6))
        said = "You can’t undo this."
        if self._links() is None:
            said = f"{said} Hardlinks are not detected."
        frame.write_centred(x, y, width, said, palette.faint)
        y += 1
        offered = self.choices()
        notes, ink_of_rest = self.lines(), palette.soft
        # No card while nothing is to be lost anywhere, unless one instance
        # was not read: its row says so.
        listing = bool(self._unread()) or (
            bool(going.torrents)
            and (len(torrents) > 1 or bool(self.target.owners))
        )
        # A question which does not fit draws no box around the names, no
        # rule between the choices and no blank line before the way out. A
        # short window also keeps the top bar, as does a taller one whose card
        # lists an instance not read; another only has to be whole.
        short = narrow.short(frame.height)
        told = bool(self.change.report)
        # What the notes keep of such a question: a row for each thing
        # which may be to count.
        kept = 5
        spared = narrow.KEPT_LINES if short or self._unread() else 4
        said_lines = len(
            by_rank(notes, width - 10, 4, kept, ink_of_rest, told=told)
        )
        whole = y - top + said_lines + bool(said_lines) + 3
        whole += 3 * len(offered) + 1 if offered else 0
        if listing:
            whole += len(self._rows(going, names)) + 2
        short = whole > frame.height - spared
        if listing and short:
            # The choices and their box, the notes and the way out follow.
            after = 2 * len(offered) + 2 if offered else 0
            after += said_lines + 3
            room = frame.height - narrow.KEPT_LINES - (y - top) - after
            named = _listed(len(torrents), room)
            rows = self._rows(going, names, named, room)
            y = self._draw_rows(frame, x + 2, y, inner, rows, boxed=False)
        elif listing:
            rows = self._rows(going, names)
            y = self._draw_rows(frame, x + 2, y, inner, rows)
        if offered:
            y = self._draw_choices(
                frame, x + 2, y, inner, offered, ruled=not short
            )
        # The blank line, the way out and the footer follow.
        room = kept if short else top + frame.height - 8 - y
        most = note_rows(notes, 4)
        lines = by_rank(notes, width - 10, most, room, ink_of_rest, told=told)
        for line, ink in lines:
            frame.write(x + 5, y, line, ink)
            y += 1
        y += 1 if lines and not short else 0
        return self._draw_cancel(frame, x + 2, y, inner)

    def _first_names(self, asked: Target) -> list[str]:
        """The names of the torrents listed, as the preview read them."""
        read = {
            one.hash: one.name
            for fresh in _previews(self.change.shown)
            for one in fresh.torrents_only.changes
        }
        listed = asked.torrents[:_NAMES]
        return [torrent_name(read.get(one.hash, one.name)) for one in listed]

    def _rows(
        self,
        going: Target,
        names: Sequence[str],
        named: int = _NAMES,
        room: int | None = None,
    ) -> list[tuple[str, str, bool]]:
        """What goes: the first `named` torrents by their name and size or,
        with every instance on screen, what each instance loses, or why one
        was not read, which warns. In `room` lines, the instances left out
        are counted, and those of them not read."""
        if self.target.owners:
            unread = self._unread()
            losses = [
                (
                    f"On {spelled(member.name)}",
                    unread.get(member.name)
                    or f"{plural(len(torrents), 'torrent')}, "
                    f"{format_bytes(sum(one.size for one in torrents))}",
                    member.name in unread,
                )
                for member, torrents in self.target.shares
            ]
            # Two lines take no less than a first one and the count.
            if room is None or len(losses) <= max(room, 2):
                return losses
            kept = max(1, room - 1)
            more = f"and {counted(len(losses) - kept)} more instances"
            lost = sum(warns for _, _, warns in losses[kept:])
            said = f"{counted(lost)} not read" if lost else ""
            return [*losses[:kept], (more, said, bool(lost))]
        listed = going.torrents[:named]
        rows = [
            (name, format_bytes(torrent.size), False)
            for name, torrent in zip(names[:named], listed, strict=True)
        ]
        more = len(going.torrents) - len(listed)
        if more > 0:
            rows.append((f"and {counted(more)} more", "", False))
        return rows

    def _draw_rows(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        rows: Sequence[tuple[str, str, bool]],
        boxed: bool = True,
    ) -> int:
        if boxed:
            draw_box(frame, x, y, width, len(rows), frame.palette.line)
        for row, (label, value, warns) in enumerate(rows, start=y + boxed):
            name = clipped(label, width - len(value) - 8)
            frame.write(x + 3, row, name, frame.palette.soft)
            if self.target.owners:
                # A count and a size: one value, in one ink.
                ink = frame.palette.warning if warns else frame.palette.text
                frame.write_right(x + width - 3, row, value, ink)
            else:
                figure(frame, x + width - 3, row, value, frame.palette.text)
        return y + len(rows) + 2 * boxed

    def _draw_choices(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        offered: Sequence[tuple[_Choice, str, str]],
        ruled: bool,
    ) -> int:
        palette = frame.palette
        rows = (3 if ruled else 2) * len(offered) - ruled
        draw_box(frame, x, y, width, rows, palette.line)
        row = y + 1
        for number, (choice, label, note) in enumerate(offered):
            if number and ruled:
                rule = "─" * (width - 6)
                frame.write(x + 3, row, rule, palette.line)
                row += 1
            if self.cursor == choice:
                for line in (row, row + 1):
                    highlight(frame, x + 1, line, width - 2)
            ready = self._ready
            safe = choice in ("torrents", "again")
            ink = palette.text if safe else palette.error
            ink = ink if ready else palette.faint
            frame.write_centred(x, row, width, label, ink, bold=ready)
            said = clipped(note, width - 4)
            under = ready and self.cursor == choice
            soft = palette.soft if under else palette.faint
            frame.write_centred(x, row + 1, width, said, soft)
            press = partial(self._press, choice)
            self.zones.append(Zone(x, row, x + width, row + 2, press))
            row += 2
        return y + rows + 2

    def _draw_cancel(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        draw_box(frame, x, y, width, 1, palette.line)
        if self.cursor == "cancel":
            highlight(frame, x + 1, y + 1, width - 2)
        label = "Close" if self.change.sending else "Cancel"
        frame.write_centred(x, y + 1, width, label, bold=True)
        self.zones.append(Zone(x, y, x + width, y + 3, self.stage.close))
        return y + 3

    # -- keys and pointer ----------------------------------------------------

    @property
    def _ready(self) -> bool:
        return self.change.ready and not self._rereading

    def _press(self, choice: _Choice) -> None:
        """Send it, once read. What is shown next is chosen anew."""
        if self._ready:
            if choice == "again":
                self.change.confirm()
            else:
                self.change.send(choice)
            self.cursor = None

    def hints(self) -> Sequence[Hint | None]:
        if self.change.sending:
            return (Hint("esc", "Close"),)
        change = self.change
        waiting = change.waiting or (change.ready and self._rereading)
        return choosing_hints(
            self.cursor, ready=self._ready, waiting=waiting, again=change.again
        )

    def press_key(self, key: str) -> bool:
        """Every key stays here: nothing typed may quit."""
        if key == "escape" or (key == "enter" and self.cursor == "cancel"):
            self.stage.close()
        elif self.change.sending:
            pass
        elif key == "enter":
            if self.cursor is not None and self.cursor != "cancel":
                self._press(self.cursor)
        elif key in ("up", "down", "tab", "shift+tab"):
            self._move(1 if key in ("down", "tab") else -1)
        return True

    def _move(self, step: int) -> None:
        order: list[_Choice | Literal["cancel"]] = [
            choice for choice, _, _ in self.choices()
        ]
        order.append("cancel")
        self.cursor = stepped(order, self.cursor, step)

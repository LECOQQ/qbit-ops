"""What deleting torrents with their files would free, when a page asks each
instance itself."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any, NamedTuple

from qbit_core.features.shared_files import DeleteFilesReport
from qbit_core.features.space import SpaceUsage
from qbit_core.shared.parsers import format_bytes
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.pages.space_data import reports_together
from qbit_ops.tui.canvas.stage import Page
from qbit_ops.tui.state import TuiController


class _Sized(NamedTuple):
    """What one instance answered of its part of a target."""

    hashes: tuple[str, ...]
    #: The space reading it was asked at.
    usage: SpaceUsage | None
    #: What of its listing the answer rests on.
    basis: object = None
    report: DeleteFilesReport | None = None
    failed: bool = False


def _size(
    controller: TuiController,
    hashes: tuple[str, ...],
    kept: _Sized | None,
    wanted: Callable[[], bool],
) -> tuple[object, DeleteFilesReport | None]:
    """Off the interface thread: both walk the whole listing. The file lists
    are read again only if what `kept` rests on has changed."""
    basis = controller.freed_basis(hashes)
    if kept is not None and basis == kept.basis:
        return basis, kept.report
    freed = controller.collect_freed(hashes, wanted)
    return basis, None if freed is None else freed[1]


class Sizing:
    """The torrents a page targets on each instance, by their own hashes,
    and what each instance answered of them."""

    def __init__(self, page: Page) -> None:
        self.stage = page.stage
        #: Nothing is wanted of a page that left the screen.
        self._page = page
        self._parts: Mapping[str, tuple[str, ...]] = {}
        self._sized: dict[str, _Sized] = {}

    def ask(self, parts: Mapping[str, tuple[str, ...]]) -> bool:
        """Ask each targeted instance, one at a time, and again once its
        space has been read since. True while an answer is owed."""
        self._parts = parts
        for member in together.members(self.stage):
            name, usage = member.name, member.state.space.value
            hashes = parts.get(name)
            if hashes is None or not member.answering:
                continue
            known = self._sized.get(name)
            if known is not None and known.hashes != hashes:
                known = None
            if known is not None and known.usage is usage:
                continue
            if not member.controller.may_read_data():
                continue
            self._ask(name, member.controller, _Sized(hashes, usage), known)
            return True
        return False

    def _ask(
        self,
        name: str,
        controller: TuiController,
        asked: _Sized,
        known: _Sized | None,
    ) -> None:
        def wanted() -> bool:
            return self._page.shown and self._parts.get(name) == asked.hashes

        def done(answer: Any, error: Exception | None) -> None:
            if error is not None:
                self._sized[name] = asked._replace(failed=True)
            elif answer[1] is not None:
                basis, report = answer
                self._sized[name] = asked._replace(basis=basis, report=report)

        kept = None if known is None or known.failed else known
        work = partial(_size, controller, asked.hashes, kept, wanted)
        self.stage.read(work, done)

    def kept(
        self, parts: Mapping[str, tuple[str, ...]]
    ) -> set[tuple[str, str]]:
        """The instance and lowercase hash of each torrent whose files stay,
        of those `report` answers for."""
        return {
            (name, shared.hash.lower())
            for name, hashes in parts.items()
            if (known := self._sized.get(name)) is not None
            and known.hashes == hashes
            and known.report is not None
            for shared in known.report.shared
        }

    def report(
        self, parts: Mapping[str, tuple[str, ...]]
    ) -> tuple[DeleteFilesReport | None, bool]:
        """What the targeted instances answered, as one report, once each
        has, and whether one could not be read."""
        reports = []
        failed = False
        for name, hashes in parts.items():
            known = self._sized.get(name)
            if known is None or known.hashes != hashes:
                continue
            failed = failed or known.failed
            if known.report is not None:
                reports.append(known.report)
        if len(reports) < len(parts):
            return None, failed
        return reports_together(reports), failed


def freed_words(
    report: DeleteFilesReport, *, at_least: bool = False
) -> str | None:
    """What `report` frees as a figure, `None` while it says none."""
    at_least = at_least or report.freed_is_minimum
    if not report.freed_bytes:
        # "At least nothing" would say nothing.
        unknown = report.freed_bytes is None or at_least
        return None if unknown else "nothing"
    return f"{'≥ ' if at_least else ''}{format_bytes(report.freed_bytes)}"


def by_instance(names: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """The hashes of each instance among these `together.key` names."""
    found: dict[str, list[str]] = {}
    for one in names:
        instance, torrent_hash = together.split(one)
        found.setdefault(instance, []).append(torrent_hash)
    return {name: tuple(of) for name, of in found.items()}

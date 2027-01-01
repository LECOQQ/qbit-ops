"""The backup of one instance and its restore, independent of Textual.

A backup holds raw tracker keys: nothing else of the TUI reads or writes one.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qbit_core.features.backup import (
    BackupExportError,
    BackupRestorePlan,
    BackupRestoreResult,
    apply_backup_restore,
    count_rss_rules,
    export_destination_problem,
    export_instance_state,
    load_export_file,
    plan_backup_restore,
    write_export_file,
)
from qbit_core.features.status import read_server_versions
from qbit_core.features.trackers import redact_tracker_identity
from qbit_core.qbit.protocols import QbitClient
from qbit_ops import __version__
from qbit_ops.changes_store import foretold
from qbit_ops.config import load_instance_config, load_qbit_config
from qbit_ops.history_store import note_backup, read_backup
from qbit_ops.tui.client_guard import AbandonedReadError

if TYPE_CHECKING:
    from qbit_ops.tui.state import TuiController

#: Characters kept of each end of the address a backup file names.
_ADDRESS_END = 500


@dataclass(frozen=True)
class RestorePreview:
    """What restoring a backup would write, and the client it was read
    from."""

    plan: BackupRestorePlan
    #: The file as read: it holds tracker keys.
    export: Mapping[str, Any] = field(repr=False)
    client_identity: int
    #: The address the file was made from, when it is another one; empty
    #: when the file does not say it.
    other_address: str | None = None
    #: What undo will not give back, as the commands say it.
    notes: tuple[str, ...] = ()


def _other_address(export: Mapping[str, Any], host: str | None) -> str | None:
    """The address `export` was made from, when it is not `host`; empty
    when it names none that can be read."""
    metadata = export.get("metadata")
    written = (
        metadata.get("qbit_host") if isinstance(metadata, Mapping) else None
    )
    if not isinstance(written, str) or not written.strip():
        return ""
    try:
        theirs = redact_tracker_identity(written)
    except ValueError:
        return ""
    if host is None or theirs == redact_tracker_identity(host):
        return None
    # Whoever made the file chose it: cleaned and bounded here, once. A line
    # separator takes no cell, yet a wrapped line is split on it.
    theirs = " ".join(theirs.split())
    if len(theirs) > 2 * _ADDRESS_END:
        theirs = f"{theirs[:_ADDRESS_END]}…{theirs[-_ADDRESS_END:]}"
    return theirs


def _refuse_destination(path: Path) -> None:
    """A backup creates its file, it replaces none."""
    problem = export_destination_problem(path)
    if problem is None and os.path.lexists(path):
        problem = "that file exists. Give another name"
    if problem is not None:
        raise BackupExportError(f"Not written, {problem}.")


def _write_to_the_end(path: Path, exported: dict[str, Any]) -> None:
    """Write on a thread the process waits for: quitting must not leave the
    file half written."""
    failed: list[Exception] = []

    def write() -> None:
        try:
            write_export_file(path, exported)
        except Exception as error:
            failed.append(error)

    writer = threading.Thread(target=write, daemon=False)
    writer.start()
    writer.join()
    if failed:
        raise failed[0]


class Backups:
    """Write the backup of one instance, and restore one to it. Worker
    threads only."""

    def __init__(self, controller: TuiController) -> None:
        self._controller = controller

    def read_rss_rule_count(
        self, still_wanted: Callable[[], bool] | None = None
    ) -> int | None:
        """How many RSS rules a backup would hold, `None` if unknown.
        Worker threads only."""
        try:
            with self._controller.remote_operation(still_wanted) as client:
                return count_rss_rules(client)
        except AbandonedReadError:
            return None

    def write_backup(
        self,
        path: Path,
        still_wanted: Callable[[], bool] = lambda: True,
        *,
        shown_by: int | None = None,
    ) -> Mapping[str, Any] | None:
        """Export the instance to `path`, which must not exist, and return
        the summary of what it holds. Worker threads only. `None`: nothing
        was written.

        With `shown_by`, the `client_identity` of the listing that was on
        screen, a client built since is not read.
        """
        _refuse_destination(path)
        config = (
            load_qbit_config(apply_settings=False)
            if self._controller.name is None
            else load_instance_config(self._controller.name)
        )

        def keep_on(completed: int, total: int) -> None:
            if not still_wanted():
                raise AbandonedReadError

        try:
            with self._controller.remote_operation(still_wanted) as client:
                if shown_by not in (None, self._controller.client_identity):
                    raise BackupExportError(
                        "The instance reconnected: close this, then reopen."
                    )
                version, api = read_server_versions(client)
                # The file names the instance it was read from, which the
                # configuration may no longer do.
                host = getattr(client, "host", None) or config.host
                exported = export_instance_state(
                    client,
                    replace(config, host=host),
                    qbit_ops_version=__version__,
                    qbittorrent_version=version or "unknown",
                    web_api_version=api or "unknown",
                    on_progress=keep_on,
                )
        except AbandonedReadError:
            return None
        if not still_wanted():
            return None
        # Asked again: reading a large library takes a while.
        _refuse_destination(path)
        _write_to_the_end(path, exported)
        return exported["summary"]

    def read_restore_preview(
        self, path: Path, still_wanted: Callable[[], bool] = lambda: True
    ) -> RestorePreview | None:
        """What restoring `path` would write. Reads only, on worker threads.
        `None`: no longer wanted."""
        if not os.access(path, os.R_OK):
            raise BackupExportError("The file cannot be read.")
        try:
            export = load_export_file(path)
        except BackupExportError as error:
            # A read that fails may pass: only what was read says what it is.
            raise BackupExportError(
                "The file cannot be read."
                if isinstance(error.__cause__, OSError)
                else "This is not a qbit-ops backup."
            ) from None
        try:
            with self._controller.remote_operation(still_wanted) as client:
                return self._restore_preview(client, export, still_wanted)
        except AbandonedReadError:
            return None

    def _restore_preview(
        self,
        client: QbitClient,
        export: Mapping[str, Any],
        still_wanted: Callable[[], bool],
    ) -> RestorePreview:
        def keep_on(completed: int, total: int) -> None:
            if not still_wanted():
                raise AbandonedReadError

        plan = plan_backup_restore(client, dict(export), on_progress=keep_on)
        notes = foretold(plan) if plan.has_changes else ()
        return RestorePreview(
            plan,
            export,
            self._controller.client_identity,
            # The address of this client, as the backup was written with its.
            _other_address(
                export, getattr(client, "host", None) or self._controller.host
            ),
            notes,
        )

    def apply_restore(
        self,
        shown: RestorePreview,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> RestorePreview | BackupRestoreResult | None:
        """Write what `shown` says, if a new read still says it. Blocking,
        worker threads only.

        A preview: nothing sent, and it is what would be written now.
        `None`: nothing sent, `still_wanted` said no.
        """
        self._controller.refuse_halted()
        try:
            with self._controller.remote_operation(still_wanted) as client:
                fresh = self._restore_preview(
                    client, shown.export, still_wanted
                )
                # A connection opened since is a difference too.
                if fresh != shown:
                    return fresh
                if not still_wanted():
                    return None
                # Set first: a restore failing halfway has still changed
                # things.
                self._controller.library_owed = True
                if fresh.plan.tracker_changes:
                    self._controller.trackers_owed = True
                self._controller.state.journal_failure = None
                done: list[BackupRestoreResult] = []

                def restore() -> None:
                    done.append(
                        apply_backup_restore(
                            client,
                            fresh.plan,
                            still_wanted=self._controller.unless_halted(
                                still_wanted
                            ),
                        )
                    )

                self._controller.mutations.record_and_apply(
                    client,
                    fresh.plan,
                    restore,
                    incomplete=lambda: any(
                        bool(result.failures) or result.stopped
                        for result in done
                    ),
                    unanswered=lambda: any(
                        failure.unanswered
                        for result in done
                        for failure in result.failures
                    ),
                    still_wanted=still_wanted,
                )
                return done[0] if done else None
        except AbandonedReadError:
            return None


def note_last_backup(controller: TuiController) -> None:
    """Keep that this instance was just backed up, filed as its history is."""
    host = controller.history_host
    if host is not None:
        note_backup(host, int(time.time()))


def last_backup(controller: TuiController) -> datetime | None:
    """When this instance was last backed up, `None` when not known."""
    host = controller.history_host
    at = None if host is None else read_backup(host)
    return None if at is None else datetime.fromtimestamp(at, UTC)

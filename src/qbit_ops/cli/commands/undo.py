"""`qbit-ops undo`: preview, then put back what a change altered."""

from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any

import typer

from qbit_core.errors import ErrorCategory
from qbit_core.features.undo import (
    ChangeRecord,
    RecordedTorrent,
    UndoPlan,
    ValueChange,
    apply_undo,
    plan_undo,
)
from qbit_core.shared.execution import MutationOperation, MutationStatus
from qbit_ops.changes_store import (
    JournalEntry,
    address_keys,
    instance_keys,
    mark_if_back,
    mark_undone,
    read_journal,
    refusal,
    reread,
)
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.commands._shared import (
    CLI_COMMAND_PATH,
    exit_if_no_targeted_matches,
    run_mutation,
)
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import DryRunOption, VerboseOption
from qbit_ops.cli.validation import format_metavar, validate_format_support
from qbit_ops.cli.wording import cli_message, on_selected_instance
from qbit_ops.config import (
    ConfigError,
    listed_instances,
    load_qbit_config,
    named_instance,
    reading_instance,
)

CHANGED_SINCE_PREVIEW = (
    "This change or its torrents changed since the preview: nothing was "
    "restored. Run undo again."
)
PARTLY_UNDONE = "Partly undone since."
CONFIGURATION_UNREAD = (
    "This change was applied to instance {name}, whose configuration cannot "
    "be read."
)
NOT_FINISHED = (
    "This change did not finish and may not have been made: a value set "
    "since to the same thing would be put back too."
)
NOTHING_IN_LATEST = (
    "Nothing to restore in the latest change not undone yet: to reach an "
    "earlier one, name its ID from"
)
_ALREADY_UNDONE = "This change was already undone."
# `undo` renders the formats `backup restore` does.
_FORMATS_OF = "backup_restore"


def _undo_command(arguments: str) -> str:
    """A `qbit-ops undo` command that reads the instance this one reads."""
    return on_selected_instance(f"qbit-ops undo {arguments}")


def _label(action: str) -> str:
    return CLI_COMMAND_PATH[MutationOperation(action)]


@dataclass(frozen=True)
class _Reader:
    """The instance undo reads, and the address keys of each listed one."""

    keys: tuple[str, ...]
    name: str | None  # `None` without a list
    listed: dict[str, tuple[str, ...]]
    unread: frozenset[str] = frozenset()  # listed, configuration unreadable

    def owner(self, entry: JournalEntry) -> str | None:
        """The listed instance `entry` is to be undone on: the one of its
        name at its address, else (a rename) any at that address."""
        here = [n for n, keys in self.listed.items() if entry.instance in keys]
        if entry.name in here:
            return entry.name
        if self.name in here:
            return self.name
        return here[0] if here else None


def _reader(keys: tuple[str, ...]) -> _Reader:
    name = named_instance()
    listed: dict[str, tuple[str, ...]] = {}
    unread: set[str] = set()
    if name is not None:
        for other in listed_instances()[0]:
            try:
                with reading_instance(other):
                    host = load_qbit_config(apply_settings=False).host
            except ConfigError:
                unread.add(other)
                continue
            listed[other] = address_keys(host)
    return _Reader(keys, name, listed, frozenset(unread))


def _refusal(entry: JournalEntry, reader: _Reader) -> str | None:
    """`changes_store.refusal`, saying which instance holds the change."""
    reason = refusal(entry, reader.keys)
    if entry.record is None or reader.name is None:
        return reason
    owner = reader.owner(entry)
    if owner is None:
        if entry.name in reader.unread:
            return CONFIGURATION_UNREAD.format(name=entry.name)
        if entry.name and entry.instance not in reader.keys:
            return (
                f"This change was applied to instance {entry.name}, which is "
                "no longer configured at that address."
            )
    elif owner != reader.name:
        return (
            f"This change was applied to instance {owner}: give "
            f"--instance {owner}."
        )
    return reason


def _note(entry: JournalEntry, reader: _Reader) -> str:
    kept = entry.record.kept if entry.record else ()
    if entry.undone_at is not None:
        return PARTLY_UNDONE if kept else "Undone since."
    reason = _refusal(entry, reader)
    finished = entry.record is None or entry.state == "applied"
    unfinished = [] if finished else ["Did not finish."]
    return " ".join([*unfinished, *(kept if reason is None else (reason,))])


def _list_changes(
    entries: list[JournalEntry], reader: _Reader, output_format: OutputFormat
) -> None:
    named = reader.name is not None or any(entry.name for entry in entries)
    rows = [
        {
            "id": entry.id,
            "at": entry.at,
            "action": entry.record.action if entry.record else None,
            "torrents": entry.record.count if entry.record else None,
            "note": _note(entry, reader),
        }
        # By its name now, else the one it was recorded under.
        | (
            {"instance": reader.owner(entry) or entry.name or None}
            if named
            else {}
        )
        for entry in entries
    ]
    if output_format == OutputFormat.json:
        rendering.print_json_output({"changes": rows})
        return
    if not rows:
        rendering.print_notice("No change recorded.")
        return
    columns = ["ID", "Applied (UTC)", "Action", "Torrents", "Note"]
    cells = [
        [
            str(row["id"]),
            str(row["at"]),
            "-" if row["action"] is None else _label(str(row["action"])),
            "-" if row["torrents"] is None else str(row["torrents"]),
            str(row["note"]),
        ]
        for row in rows
    ]
    if named:
        columns.insert(-1, "Instance")
        for line, row in zip(cells, rows, strict=True):
            line.insert(-1, str(row["instance"] or "-"))
    rendering.print_table(
        "Changes", columns, cells, fold_columns={"ID", "Note"}
    )


def _choose(
    entries: list[JournalEntry], change_id: str | None, reader: _Reader
) -> JournalEntry:
    """The entry to undo: the one named, or the latest still to be undone
    on this instance."""
    if change_id is not None:
        found = next((e for e in entries if e.id == change_id), None)
    else:
        found = next(
            (
                e
                for e in entries
                if e.record is None
                or (
                    e.instance in reader.keys
                    and reader.owner(e) in (None, reader.name)
                    and e.undone_at is None
                    and e.record.action != MutationOperation.UNDO.value
                )
            ),
            None,
        )
    if found is None:
        error_boundary.fail(
            (
                "No change to undo."
                if change_id is None
                else "No change has this ID: see "
                f"`{_undo_command('--list')}`."
            ),
            ErrorCategory.NOT_FOUND,
            exit_code=ExitCode.NO_MATCH,
        )
    reason = _refusal(found, reader)
    if reason is not None:
        # An older change is never undone in the place of the latest one.
        if change_id is None:
            reason = (
                f"The latest change, {found.id}: {reason} Name an earlier one "
                f"(see `{_undo_command('--list')}`)."
            )
        error_boundary.fail(reason, ErrorCategory.INVALID_INPUT)
    return found


def _describe(change: ValueChange) -> str:
    """What restoring `change` does, from its value now to the restored."""
    match change.kind:
        case "run" | "category":
            return (
                f"{change.kind}: {change.before or 'none'} -> "
                f"{change.after or 'none'}"
            )
        case "tag":
            verb = "add" if change.after else "remove"
            return f"{verb} tag {change.key}"
        case "download_limit" | "upload_limit":
            name = change.kind.replace("_", " ")
            return f"{name} (B/s, 0 = none): {change.before} -> {change.after}"
        case "tracker":
            # A recorded URL is bare: it is named, not masked.
            url = change.key
            if change.into:
                return f"rename tracker back to {url}"
            return f"{'add' if change.after else 'remove'} tracker {url}"
        case "present":
            return ""


def _restores(plan: UndoPlan) -> list[dict[str, Any]]:
    return [
        {
            "hash": torrent.hash,
            "name": torrent.name,
            "changes": [_describe(change) for change in torrent.changes],
        }
        for torrent in plan.changes
    ]


def _gone(torrents: tuple[RecordedTorrent, ...]) -> list[dict[str, str]]:
    return [{"hash": t.hash, "name": t.name} for t in torrents]


def _print_untouched(plan: UndoPlan) -> None:
    """Name every value left as it is, and every torrent no longer there."""
    rows = [[left.name, left.hash, left.reason] for left in plan.left]
    rows += [[t.name, t.hash, "no longer there"] for t in plan.gone]
    if rows:
        rendering.print_table(
            "Left unchanged",
            ["Name", "Hash", "Info"],
            rows,
            readable_name=True,
        )


def _check_unchanged(
    client: Any, entry: JournalEntry, record: ChangeRecord, plan: UndoPlan
) -> None:
    """Refuse unless the entry and the plan still read as they were shown:
    the question may have stayed open."""
    current = reread(entry)
    unchanged = current.record == record and current.undone_at is None
    if unchanged:
        with error_boundary.qbit_error_boundary():
            unchanged = plan_undo(client, record) == plan
    if not unchanged:
        error_boundary.fail(CHANGED_SINCE_PREVIEW)


def _print_restores(
    entry: JournalEntry, plan: UndoPlan, *, applied: bool, verbose: bool
) -> None:
    """List the restores when asked, and end a preview with its command."""
    if verbose and plan.changes:
        rendering.print_table(
            "Restored" if applied else "Would restore",
            ["Name", "Hash", "Info"],
            [
                [row["name"], row["hash"], row["changes"]]
                for row in _restores(plan)
            ],
            readable_name=True,
        )
    if not applied and plan.changes:
        command = _undo_command(f"{entry.id} --no-dry-run")
        rendering.print_line(f"Apply with: {command}")  # a wrap would cut it


def _warn_before_restoring(
    record: ChangeRecord, plan: UndoPlan, *, unfinished: bool
) -> None:
    if unfinished:
        rendering.print_warning(NOT_FINISHED)
    for kept in record.kept:
        rendering.print_warning(kept)
    if any(c.kind == "category" for t in plan.changes for c in t.changes):
        rendering.print_warning(
            "Restoring a category may move files under Automatic Torrent "
            "Management."
        )


def undo_command(
    change_id: Annotated[
        str | None,
        typer.Argument(
            metavar="ID",
            help="Change to undo, as --list shows it. The latest by default.",
        ),
    ] = None,
    list_changes: Annotated[
        bool,
        typer.Option("--list", help="List the recorded changes."),
    ] = False,
    dry_run: DryRunOption = True,
    assume_yes: Annotated[
        bool,
        typer.Option("--yes", help="Skip confirmation for real execution."),
    ] = False,
    verbose: VerboseOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar(_FORMATS_OF),
        ),
    ] = OutputFormat.table,
) -> None:
    """Put back what an applied change altered.

    A value changed since is left as it is and named. A deletion, an
    added or imported torrent and a passkey rotation cannot be undone.
    """
    validate_format_support(_FORMATS_OF, output_format)
    if list_changes and (change_id is not None or not dry_run):
        error_boundary.fail(
            "--list only lists: it takes no ID and no --no-dry-run.",
            ErrorCategory.INVALID_INPUT,
        )

    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
    reader = _reader(instance_keys(client))
    entries = read_journal()
    if list_changes:
        _list_changes(entries, reader, output_format)
        return

    entry = _choose(entries, change_id, reader)
    record = entry.record
    assert record is not None
    if entry.undone_at is not None:
        if output_format == OutputFormat.json:
            fleet.emit_json(
                {"change": entry.id, "status": MutationStatus.NO_CHANGES}
            )
        else:
            rendering.print_notice(_ALREADY_UNDONE)
        return

    with error_boundary.qbit_error_boundary():
        plan = plan_undo(client, record)

    unfinished = entry.state in ("applying", "unconfirmed")
    _warn_before_restoring(record, plan, unfinished=unfinished)

    def _apply() -> None:
        try:
            apply_undo(client, plan)
        except RuntimeError as error:
            error_boundary.fail(cli_message(error))

    status = MutationStatus.PREVIEW
    printed = False

    def _summary(reached: MutationStatus) -> dict[str, Any]:
        nonlocal status
        status = reached
        return {
            "change": entry.id,
            "applied_at": entry.at,
            "action": _label(record.action),
            "torrents": plan.scanned,
            "to_restore": len(plan.changes),
            "already_as_before": plan.already,
            "changed_since": len(plan.left),
            "no_longer_there": len(plan.gone),
            "status": reached,
        }

    def _details(_applied: bool) -> None:
        nonlocal printed
        if not printed:
            printed = True
            _print_untouched(plan)

    marked = False
    applied = run_mutation(
        operation=MutationOperation.UNDO,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=plan.scanned,
        has_changes=bool(plan.changes),
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=_summary,
        confirmation_message=(
            f"Undo `{_label(record.action)}` on {len(plan.changes)} "
            "torrent(s)?"
        ),
        quiet=output_format == OutputFormat.json,
        details=_details,
        recheck=partial(_check_unchanged, client, entry, record, plan),
    )
    if applied:
        mark_undone(
            entry,
            rendering.print_warning,
            some_left=bool(plan.left or plan.gone),
        )
    elif not dry_run:
        marked = mark_if_back(entry, plan, rendering.print_warning)

    if output_format == OutputFormat.json:
        fleet.emit_json(
            {
                "change": entry.id,
                "action": record.action,
                "applied_at": entry.at,
                "dry_run": not applied,
                "status": status,
                "restores": _restores(plan),
                "left": [vars(left) for left in plan.left],
                "gone": _gone(plan.gone),
                "already_as_before": plan.already,
                "not_restored": list(record.kept),
                "unfinished": unfinished,
            }
        )
    else:
        # A plan with nothing to restore lists no details of its own.
        _details(applied)
        _print_restores(entry, plan, applied=applied, verbose=verbose)

    # Without an ID, an entry which is not marked answers every time.
    if change_id is None and not plan.changes and not marked:
        rendering.print_warning(
            f"{NOTHING_IN_LATEST} `{_undo_command('--list')}`."
        )
    exit_if_no_targeted_matches(plan.scanned)


def register(app: typer.Typer) -> None:
    app.command(
        name="undo",
        **with_examples(
            "qbit-ops undo",
            "qbit-ops undo --no-dry-run",
        ),
    )(error_boundary.catch_internal_errors(undo_command))

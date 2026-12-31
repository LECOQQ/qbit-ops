"""Mutation-flow orchestration shared across command groups."""

import sys
from collections.abc import Callable
from functools import partial
from typing import Any, NoReturn

import typer

from qbit_core.errors import ErrorCategory, InvalidInputError, require_non_blank
from qbit_core.features.trackers import (
    PASSKEY_PLACEHOLDER,
    fill_passkey_template,
)
from qbit_core.features.undo import irreversible_reason
from qbit_core.shared.execution import (
    MUTATION_RISK,
    ExecutionDecision,
    ExecutionPolicy,
    MutationOperation,
    MutationStatus,
)
from qbit_core.shared.inspection import Inspection, select_and_inspect
from qbit_core.shared.selection import (
    HashListError,
    ListedHash,
    SelectionRequest,
    TorrentFilter,
    UnknownListedHashError,
    validate_selection_request,
)
from qbit_ops.changes_store import foretold, record_and_apply
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.wording import CONFIRM_REMEDY, cli_message
from qbit_ops.history_store import HistoryFileError
from qbit_ops.tui_preferences import tui_preferences_path

# The CLI's own spelling for each `MutationOperation` -- the literal
# Typer command path an operator types. `qbit_core.shared.execution`
# only names *what* mutates, never how the CLI invokes it; this
# correspondence is a CLI-layer concern and stays here. Tests assert
# this dict covers every `MutationOperation` and matches the app's
# actual registered commands, so it cannot drift from either side.
CLI_COMMAND_PATH: dict[MutationOperation, str] = {
    MutationOperation.TORRENTS_PAUSE: "torrents pause",
    MutationOperation.TORRENTS_RESUME: "torrents resume",
    MutationOperation.TORRENTS_START: "torrents start",
    MutationOperation.TORRENTS_REANNOUNCE: "torrents reannounce",
    MutationOperation.TORRENTS_DELETE: "torrents delete",
    MutationOperation.TORRENTS_IMPORT: "torrents import",
    MutationOperation.TORRENTS_ADD: "torrents add",
    MutationOperation.TORRENTS_CATEGORY_SET: "torrents category set",
    MutationOperation.TORRENTS_CATEGORY_CLEAR: "torrents category clear",
    MutationOperation.TORRENTS_TAG_ADD: "torrents tag add",
    MutationOperation.TORRENTS_TAG_REMOVE: "torrents tag remove",
    MutationOperation.TORRENTS_THROTTLE: "torrents throttle",
    MutationOperation.BACKUP_RESTORE: "backup restore",
    MutationOperation.TRACKERS_ADD_IF_PRESENT: "trackers add-if-present",
    MutationOperation.TRACKERS_REMOVE: "trackers remove",
    MutationOperation.TRACKERS_REPLACE: "trackers replace",
    MutationOperation.TRACKERS_REPLACE_PASSKEY: "trackers replace-passkey",
    MutationOperation.UNDO: "undo",
}


def _status_after_apply(
    incomplete: Callable[[], bool] | None,
) -> MutationStatus:
    if incomplete is not None and incomplete():
        return MutationStatus.INCOMPLETE
    return MutationStatus.APPLIED


def _warned_and_journaled(
    operation: MutationOperation,
    record: tuple[Any, Any],
    apply_fn: Callable[[], object],
    incomplete: Callable[[], bool] | None,
    unanswered: Callable[[], bool] | None,
    recheck: Callable[[], None] | None,
    in_question: str,
) -> Callable[[], None]:
    """Warn of what cannot be undone, and return `apply_fn` as recorded in
    the change journal, `recheck()` run first. `in_question` is what the
    question to come already says."""
    client, plan = record
    for note in foretold(operation, plan):
        if note != in_question:
            rendering.print_warning(note)
    journaled = partial(
        record_and_apply,
        client,
        operation,
        plan,
        apply_fn,
        warn=rendering.print_warning,
        incomplete=incomplete,
        unanswered=unanswered,
    )

    def _checked() -> None:
        if recheck is not None:
            recheck()
        journaled()

    return _checked


def run_mutation(
    *,
    operation: MutationOperation,
    dry_run: bool,
    assume_yes: bool,
    matched: int,
    has_changes: bool,
    apply_fn: Callable[[], object],
    record: tuple[Any, Any],
    summary_rows: Callable[[MutationStatus], dict[str, Any]],
    confirmation_message: str | None = None,
    question_start: str = "Apply to",
    quiet: bool = False,
    details: Callable[[bool], None] | None = None,
    incomplete: Callable[[], bool] | None = None,
    unanswered: Callable[[], bool] | None = None,
    recheck: Callable[[], None] | None = None,
    then: Callable[[bool], None] | None = None,
    targets: int | None = None,
) -> bool:
    """Run the shared confirm/apply/refuse flow for an already-built plan.

    `matched` and `has_changes` are separate: a plan can match targets
    without any actual change to apply, distinguishing `NO_MATCH` (the
    selector matched nothing) from `NO_CHANGES` (matched, but already
    satisfied) -- neither ever prompts or calls a mutation API. Returns
    whether the plan was applied; exits via `typer.Exit` on a
    non-interactive refusal or a declined confirmation. `quiet` skips
    the Rich summary table -- for a command that also offers `--format
    json`, so stdout carries only the JSON payload. `details(applied)`
    lists what the plan touches: it runs after the preview summary, so
    it is on screen before any question, and again after the changes
    were made. `incomplete()`, asked once the changes were made, says
    that the server did not take them all: the summary then reads
    `INCOMPLETE` and nothing says "Applied.". `unanswered()` says that one
    of them was left without an answer. `record` is the client and
    the plan the change journal reads before `apply_fn` runs.
    `recheck()` runs just before, after any question, and exits when the
    plan no longer holds. `then(applied)` is what the command does once the
    plan is settled. Over several instances nothing is applied here: the
    step is kept, `targets` saying how many torrents it would change, for
    one confirmation of them all, which `question_start` opens. A preview
    ends on how to apply it.
    """
    policy = ExecutionPolicy(
        dry_run=dry_run,
        assume_yes=assume_yes,
        interactive=rendering.is_interactive_terminal(),
        risk=MUTATION_RISK[operation],
    )

    def _print(status: MutationStatus) -> None:
        # `summary_rows` is called even when quiet, because a caller that
        # renders its own payload still needs to learn the status --
        # without the call it reads the default and reports `preview` on a
        # mutation that was applied.
        rows = summary_rows(status)
        if not quiet:
            rendering.print_summary(fleet.named(rows))

    step = fleet.Step(
        matched=matched,
        targets=matched if targets is None else targets,
        policy=policy,
        refusal=policy.refusal_message(
            CLI_COMMAND_PATH[operation], remedy=CONFIRM_REMEDY
        ),
        incomplete=incomplete,
        show=_print,
        details=None if quiet else details,
        then=then,
        question=confirmation_message,
        question_start=question_start,
        lasting=irreversible_reason(operation) or "",
    )
    status = MutationStatus.PREVIEW
    if matched == 0:
        status = MutationStatus.NO_MATCH
    elif not has_changes:
        status = MutationStatus.NO_CHANGES
    # Over several instances, the one question under every preview says it.
    asked = (
        fleet.planning()
        and policy.decide() is ExecutionDecision.APPLY_WITH_PROMPT
    )
    prepare = partial(
        _warned_and_journaled,
        operation,
        record,
        apply_fn,
        incomplete,
        unanswered,
        recheck,
        step.lasting if asked else "",
    )
    if fleet.planning():
        _keep_step(step, status, prepare)
        return False
    applied = _apply_now(step, status, prepare, quiet)
    if then is not None:
        then(applied)
    # `undo` names the change in the command it gives.
    if (
        policy.decide() is ExecutionDecision.PREVIEW_ONLY
        and status is MutationStatus.PREVIEW
        and operation is not MutationOperation.UNDO
        and not quiet
    ):
        rendering.print_how_to_apply()
    return applied


def _keep_step(
    step: fleet.Step,
    status: MutationStatus,
    prepare: Callable[[], Callable[[], None]],
) -> None:
    """Show what one instance would receive, and keep it for later."""
    if status is MutationStatus.PREVIEW:
        step.apply = prepare()
    step.show(status)
    if step.apply is not None and step.details is not None:
        step.details(False)
    fleet.add(step)


def _apply_now(
    step: fleet.Step,
    status: MutationStatus,
    prepare: Callable[[], Callable[[], None]],
    quiet: bool,
) -> bool:
    """Preview, ask and apply the plan of the one instance."""
    if status is not MutationStatus.PREVIEW:
        step.show(status)
        return False

    decision = step.policy.decide()

    if decision is ExecutionDecision.REFUSE_NON_INTERACTIVE:
        error_boundary.fail(step.refusal)

    apply = prepare()

    if decision is ExecutionDecision.APPLY_WITHOUT_PROMPT:
        apply()
        step.show(_status_after_apply(step.incomplete))
        if step.details is not None:
            step.details(True)
        return True

    step.show(MutationStatus.PREVIEW)
    if step.details is not None:
        step.details(False)

    if decision is ExecutionDecision.PREVIEW_ONLY:
        return False

    assert step.question is not None
    if not rendering.confirm(step.question):
        if not quiet:
            rendering.print_cancelled()
        raise typer.Exit(code=ExitCode.SUCCESS)

    apply()
    applied = _status_after_apply(step.incomplete)
    step.show(applied)  # when quiet too: the caller's JSON reads it
    if applied is MutationStatus.APPLIED and not quiet:
        if step.details is not None:
            step.details(True)
        rendering.print_applied()
    return True


def keep_history_remedy() -> str:
    """How to have a history kept again."""
    return (
        'Set "keep_history" to "3months", "1year" or "3years" in '
        f"{tui_preferences_path()}."
    )


def unusable_history(error: HistoryFileError) -> str:
    """Why a history file is not read, and what to do about it."""
    if error.reason == "newer":
        return (
            f"A later qbit-ops wrote {error.path}: upgrade to read it. "
            "It is left as it is."
        )
    if error.reason == "damaged":
        return (
            f"{error.path} is damaged. The next recording sets it aside "
            "and starts a new history."
        )
    return f"{error.path} cannot be read."


def exit_if_no_targeted_matches(match_count: int) -> None:
    if match_count == 0:
        raise typer.Exit(code=ExitCode.NO_MATCH)


def fail_selection(error: ValueError) -> NoReturn:
    """Refuse a selection, exiting like an unknown `--hash` for a listed one."""
    if isinstance(error, UnknownListedHashError):
        error_boundary.fail(
            str(error), ErrorCategory.NOT_FOUND, exit_code=ExitCode.NO_MATCH
        )
    error_boundary.fail(cli_message(error))


def tracker_selection(
    filters: TorrentFilter, listed: tuple[ListedHash, ...] | None
) -> SelectionRequest:
    """Select by `filters`, or by the list, which then stands alone.

    Without a list no filter still means every torrent.
    """
    request = SelectionRequest(filters=filters, listed=listed)
    if listed is not None:
        try:
            validate_selection_request(request)
        except ValueError as error:
            fail_selection(error)
    return request


def inspect_selection(
    client: Any,
    request: SelectionRequest,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> Inspection:
    """`select_and_inspect`, refusing a list that matches badly."""
    try:
        inspection = select_and_inspect(
            client, request, on_progress=on_progress
        )
    except HashListError as error:
        fail_selection(error)
    # Here, not after the plan: planning can fail, and the reason an empty
    # selection is empty must still be said.
    rendering.print_unreported_wasted(inspection.selection.wasted_unreported)
    return inspection


def resolve_tracker_target(
    target: str,
    *,
    passkey_stdin: bool,
    dry_run: bool,
    assume_yes: bool,
) -> str:
    """Resolve a `--target` tracker URL, filling in a '{passkey}' placeholder.

    Without a placeholder, `target` is returned unchanged and
    `--passkey-stdin` is refused as having nothing to fill -- it would
    otherwise silently read and discard a secret. With one, the passkey
    is obtained the same way `replace-passkey` obtains its own: piped
    via `--passkey-stdin` (one line), or a hidden interactive prompt.
    Combined with real execution (`not dry_run`), stdin also needs
    `--yes`: the confirmation prompt cannot read stdin a second time --
    refused here, before any network call.
    """
    if PASSKEY_PLACEHOLDER not in target:
        if passkey_stdin:
            error_boundary.fail(
                "--passkey-stdin has no effect: --target has no "
                "'{passkey}' placeholder to fill.",
                ErrorCategory.INVALID_INPUT,
            )
        return target

    if passkey_stdin:
        if not assume_yes and not dry_run:
            error_boundary.fail(
                "--passkey-stdin with --no-dry-run also needs --yes: "
                "the confirmation prompt cannot read stdin a second time.",
                ErrorCategory.INVALID_INPUT,
            )
        passkey = sys.stdin.readline()
    elif not rendering.is_interactive_terminal():
        error_boundary.fail(
            "No terminal to prompt for the target passkey. Pipe it "
            "instead with --passkey-stdin.",
            ErrorCategory.INVALID_INPUT,
        )
    else:
        passkey = rendering.prompt_secret("Target passkey")

    try:
        passkey = require_non_blank(passkey, field_name="the target passkey")
    except InvalidInputError as error:
        error_boundary.fail(str(error), ErrorCategory.INVALID_INPUT)

    try:
        return fill_passkey_template(target, passkey)
    except RuntimeError as error:
        error_boundary.fail(cli_message(error))

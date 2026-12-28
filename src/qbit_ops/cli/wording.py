"""Word what the core reports in the CLI's flags and commands.

The core names no flag: it hands over a code and data, and this module
is the one place the command line's vocabulary is put back.
"""

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import replace

from qbit_core.config import ANY_CREDENTIALS, HOST_VARIABLE
from qbit_core.errors import RefusalCode
from qbit_core.features.doctor import DoctorCheck, DoctorReport
from qbit_core.features.explain import ExplanationReport
from qbit_core.qbit.client import failure_text
from qbit_ops.command_lines import cli_command
from qbit_ops.config import instance_host_variable, selected_instance

__all__ = [
    "CONFIRM_REMEDY",
    "cli_message",
    "in_instance_terms",
    "on_selected_instance",
    "with_cli_commands",
    "with_cli_remediations",
]

_CONNECTION_PREFIX = re.compile(r"QBIT_(?=HOST|USER|PASSWORD|API_KEY)")

_Details = Mapping[str, object]

_RANGE_FLAGS = {
    "ratio": "--ratio",
    "size": "--size",
    "progress": "--progress",
    "uploaded": "--uploaded",
    "seeding_time": "--seeded-for",
    "swarm_seeds": "--seeds",
    "wasted": "--wasted",
}
_WINDOW_FLAGS = {
    "added": ("--newer-than", "--older-than"),
    "last_activity": ("--inactive-for", "--active-within"),
    "completed_at": ("--completed-before", "--completed-within"),
}
_OVERLAP_FLAGS = {
    "categories": ("--category", "--exclude-category"),
    "states": ("--state", "--exclude-state"),
    "save_paths": ("--save-path", "--exclude-save-path"),
    "name": ("--name-contains", "--exclude-name"),
    "tags": ("--tag/--tag-all", "--exclude-tag"),
    "trackers": ("--tracker", "--exclude-tracker"),
}


def _state_value(details: _Details) -> str:
    option = "--exclude-state" if details["excluded"] else "--state"
    return (
        f"Unknown {option} value '{details['value']}'. "
        f"Supported values: {details['supported']}."
    )


def _blank_tracker(details: _Details) -> str:
    option = "--exclude-tracker" if details["excluded"] else "--tracker"
    return f"{option} must not be empty or whitespace-only."


def _impossible_range(details: _Details) -> str:
    option = _RANGE_FLAGS[str(details["criterion"])]
    return (
        f"{option}-min ({details['minimum']}) is greater than "
        f"{option}-max ({details['maximum']}); "
        "no torrent can satisfy both."
    )


def _empty_window(details: _Details) -> str:
    older, newer = _WINDOW_FLAGS[str(details["criterion"])]
    return (
        f"{older} and {newer} describe an empty time window; "
        "no torrent can satisfy both."
    )


def _required_and_excluded(details: _Details) -> str:
    option, exclude_option = _OVERLAP_FLAGS[str(details["criterion"])]
    return (
        f"'{details['value']}' is required by {option} and refused by "
        f"{exclude_option}; no torrent can satisfy both."
    )


_REFUSALS: dict[RefusalCode, Callable[[_Details], str]] = {
    RefusalCode.EXCLUSIVE_CRITERIA: lambda details: (
        f"Use --{details['first']} or --{details['second']}, not both."
    ),
    RefusalCode.UNKNOWN_STATE: _state_value,
    RefusalCode.UNKNOWN_TRACKER_HEALTH: lambda details: (
        f"Unknown --tracker-health value '{details['value']}'. "
        f"Supported values: {details['supported']}."
    ),
    RefusalCode.BLANK_TRACKER: _blank_tracker,
    RefusalCode.BLANK_TEXT: lambda details: (
        f"--{details['criterion']} was given an empty text."
    ),
    RefusalCode.UNKNOWN_SORT_FIELD: lambda details: (
        f"Unknown --sort value '{details['value']}'. "
        f"Supported values: {details['supported']}."
    ),
    RefusalCode.IMPOSSIBLE_RANGE: _impossible_range,
    RefusalCode.EMPTY_TIME_WINDOW: _empty_window,
    RefusalCode.REQUIRED_AND_EXCLUDED: _required_and_excluded,
    RefusalCode.NO_TRACKER_WITH_TRACKER: lambda _: (
        "--no-tracker cannot be combined with --tracker: a torrent cannot "
        "both have no tracker and announce to one."
    ),
    RefusalCode.NO_TRACKER_WITH_EXCLUSION: lambda _: (
        "--exclude-tracker is redundant with --no-tracker: a torrent with "
        "no tracker announces to none of them."
    ),
    RefusalCode.NO_TRACKER_WITH_HEALTH: lambda _: (
        "--no-tracker cannot be combined with --tracker-health: a torrent "
        "with no tracker has no tracker health."
    ),
    RefusalCode.NO_TRACKER_WITH_UNREGISTERED: lambda _: (
        "--no-tracker cannot be combined with --unregistered: a torrent with "
        "no tracker is not unregistered from one."
    ),
    RefusalCode.INVALID_NAME_PATTERN: lambda details: (
        f"--name-regex is not a valid regular expression: {details['reason']}."
    ),
    RefusalCode.HASH_NOT_ALONE: lambda _: (
        "Use --hash alone, without --all or any other filter."
    ),
    RefusalCode.HASH_LIST_NOT_ALONE: lambda _: (
        "Use --hashes-from alone, without --hash, --all or any filter."
    ),
    RefusalCode.ALL_NOT_ALONE: lambda _: (
        "Use --all alone, without any other filter."
    ),
    RefusalCode.NO_SELECTOR: lambda _: (
        "Provide --hash, --all, --hashes-from, or at least one filter "
        "(--category, --state, --tracker, --completed, --incomplete, "
        "--active, --inactive, --stalled, --errored, --unregistered)."
    ),
    RefusalCode.SEARCH_NEEDS_NO_TRACKER: lambda details: (
        "torrents search does not support tracker-derived filters "
        f"({details['fields']}); use `torrents list` for those criteria "
        "instead."
    ),
    RefusalCode.REPORT_CANNOT_EXCLUDE: lambda _: (
        "--exclude-tracker is not supported by `trackers status`: this "
        "report aggregates every tracker of the selected torrents, so a "
        "tracker exclusion cannot be applied to the selection. Narrow with "
        "the torrent filters, or use --tracker to restrict the report."
    ),
    RefusalCode.AMBIGUOUS_SOURCE: lambda details: (
        f"{details['listing']}Choose one with --source-index, or narrow the "
        "selection with a filter."
    ),
    RefusalCode.SOURCE_INDEX_OUT_OF_RANGE: lambda details: (
        f"--source-index {details['index']} is out of range: "
        f"{details['count']} distinct identities found "
        f"(valid range 1-{details['count']})."
    ),
}


def in_instance_terms(text: str) -> str:
    """`text` from the core, naming the connection variables of the instance
    read and not the default's. A `ConfigError` already does."""
    prefix = instance_host_variable().removesuffix("HOST")
    return _CONNECTION_PREFIX.sub(prefix, text)


def cli_message(error: BaseException) -> str:
    """Return `error`'s text in the CLI's terms.

    An error carrying no refusal code is worded by `failure_text`.
    """
    code = getattr(error, "code", None)
    if not isinstance(code, RefusalCode):
        return in_instance_terms(failure_text(error))
    return _REFUSALS[code](getattr(error, "details", {}))


CONFIRM_REMEDY = "Re-run with --yes to confirm unattended execution."


def on_selected_instance(command: str) -> str:
    """`command`, reading the instance this one was asked to read."""
    name = selected_instance()
    if name is not None:
        command += f" --instance {shlex.quote(name)}"
    return command


def with_cli_commands(report: ExplanationReport) -> ExplanationReport:
    """Return `report` with each finding's next steps as command lines."""
    return replace(
        report,
        findings=tuple(
            replace(
                finding,
                next_commands=tuple(
                    on_selected_instance(command)
                    for command in map(cli_command, finding.next_steps)
                    if command
                ),
            )
            for finding in report.findings
        ),
    )


_REMEDIATIONS = {
    "CFG001": (
        "Run 'qbit-ops init' to create the configuration "
        f"file, or set {HOST_VARIABLE} with {ANY_CREDENTIALS} "
        "in the environment."
    ),
    "TUI001": (
        "Nothing to do unless you want them: 'qbit-ops tui "
        "--small-caps-titles', or QBIT_OPS_SMALL_CAPS_TITLES=1, "
        "turns them on. If a letter then sits taller or shorter "
        "than its neighbours, the font is substituting and the "
        "default is the better look on this terminal."
    ),
}


def _with_cli_remediation(check: DoctorCheck) -> DoctorCheck:
    if check.remediation is None or check.code not in _REMEDIATIONS:
        return check
    return replace(check, remediation=_REMEDIATIONS[check.code])


def _of_instance(check: DoctorCheck) -> DoctorCheck:
    def said(text: str | None) -> str | None:
        return None if text is None else in_instance_terms(text)

    return replace(
        check,
        message=in_instance_terms(check.message),
        remediation=said(check.remediation),
        # The detail of CFG001 is a `ConfigError`.
        detail=check.detail if check.code == "CFG001" else said(check.detail),
    )


def with_cli_remediations(
    report: DoctorReport, *, explained: str | None = None
) -> DoctorReport:
    """Return `report` with the remediations that name a CLI command.

    `explained` is what is wrong in the configuration when a variable being
    unset is not the whole story. It is then the remediation of CFG001, the
    table showing no detail and `init` having nothing to add.
    """
    checks = tuple(
        _of_instance(_with_cli_remediation(check)) for check in report.checks
    )
    if explained is not None:
        checks = tuple(
            (
                replace(check, remediation=explained)
                if check.code == "CFG001"
                else check
            )
            for check in checks
        )
    return replace(report, checks=checks)

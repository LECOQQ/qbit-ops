"""Own every CLI presentation concern: Rich output, JSON/JSONL/CSV.

`cli/commands/*.py` must import this module and call its symbols as
module attributes (`rendering.print_table(...)`, not a local `from
import`): every command group shares the same interactive-terminal/
quiet/progress-feedback policy, and tests patch a single seam (e.g.
`rendering.is_interactive_terminal`) expecting it to affect every
command uniformly. Do not move Textual/TUI rendering into this module.
"""

import csv
import io
import json
import re
import sys
from collections import Counter
from collections.abc import (
    Callable,
    Collection,
    Generator,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import typer
from rich.cells import cell_len
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.prompt import Confirm, Prompt
from rich.segment import Segment
from rich.table import Table
from rich.text import Text

from qbit_core.features.backup import BackupRestorePlan, BackupRestoreResult
from qbit_core.features.category_moves import describe_category_moves
from qbit_core.features.doctor import (
    CheckStatus,
    DoctorReport,
    doctor_report_to_csv_rows,
    doctor_report_to_json_dict,
)
from qbit_core.features.explain import (
    ExplanationReport,
    ExplanationSeverity,
    explanation_report_to_dict,
    format_evidence_value,
)
from qbit_core.features.history import (
    HistoryEvent,
    HistoryGrouping,
    HistoryReport,
    history_report_to_csv,
    history_report_to_dict,
)
from qbit_core.features.peers import (
    MAX_PEER_LOOKUPS,
    PeerBreakdown,
    PeerGrouping,
    peer_breakdown_to_dict,
)
from qbit_core.features.shared_files import (
    MAX_FILE_LIST_READS,
    FreedEstimate,
    SharedFiles,
    SharedReason,
    TorrentRef,
    UnknownFreed,
)
from qbit_core.features.stats import (
    LibraryStats,
    TorrentStatsReport,
    stats_report_to_csv_rows,
    stats_report_to_dict,
)
from qbit_core.features.status import (
    Health,
    StatusGlance,
    StatusSnapshot,
    snapshot_to_csv_rows,
    snapshot_to_json_dict,
)
from qbit_core.features.torrent_import import (
    AddOutcome,
    TorrentAddPlan,
    TorrentImportPlan,
    TorrentImportResult,
)
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
)
from qbit_core.features.tracker_status import (
    TRACKER_STATUS_CSV_FIELDNAMES,
    TrackerStatusReport,
    tracker_status_report_to_csv_rows,
    tracker_status_report_to_dict,
)
from qbit_core.features.trackers import (
    PasskeyReplacementPlan,
    TrackerAdditionPlan,
    TrackerRemovalPlan,
    TrackerReplacementPlan,
    describe_tracker_url,
    make_control_characters_visible,
    redact_tracker_identity,
    sanitize_tracker_text,
    shown_name,
    without_keys,
)
from qbit_core.features.version import (
    VersionReport,
    version_report_to_json_dict,
)
from qbit_core.shared.execution import MutationStatus
from qbit_core.shared.parsers import (
    format_byte_rate,
    format_bytes,
    format_exact_duration,
    format_percentage,
)
from qbit_core.shared.search import SearchHit, SearchMode, SearchResults
from qbit_core.shared.selection import (
    ResolvedTorrent,
    Selection,
    TorrentFilter,
    describe_torrent_filter,
    format_category_label,
    torrent_filter_to_dict,
)
from qbit_core.shared.sorting import TorrentSortField
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.cli.usage_errors import hide_magnets

# What quotes or backticks hold, on one line; an apostrophe inside a word
# ("don't") opens nothing.
_QUOTED = re.compile(r"(?<!\w)'(?=\S)[^'\n]*(?<=\S)'(?!\w)|`[^`\n]+`")
# Stands for a space where a line must not break: Rich breaks on every
# Unicode space, the no-break one included.
_HELD = "\ue000"


class _SafeConsole(Console):
    """A Console whose output never carries a control character.

    Rich only strips BEL, BS, VT, FF and CR from text and escapes markup,
    so an ESC or a C1 character inside a torrent name or a tracker message
    would reach the terminal as a command. Every character of Rich's own
    output passes through `_render_buffer` after styling is decided and
    before it is written, so this is the one place that sees all of it,
    stdout and stderr alike. Rich's own style codes are produced inside
    that call, and its control segments are left alone. Line breaks and
    tabs stay: text that qbit-ops wrote itself may use them. Third-party
    text is neutralized earlier, in `literal`, line breaks included.

    Rich's highlighter is off: it repaints numbers, paths and fragments of
    addresses, and only the styles qbit-ops names belong on screen.
    """

    def __init__(self, **options: Any) -> None:
        super().__init__(highlight=False, **options)

    def print(self, *objects: Any, **options: Any) -> None:
        """Print like `Console.print`, a long message folded between words.

        `soft_wrap`, which stderr turns on, keeps a line whole for a pipe or
        a file, and a terminal would then cut it inside a word. There, it is
        broken between words only: an address longer than the screen stays in
        one piece and can still be copied.
        """
        if self.soft_wrap and self.is_terminal and "soft_wrap" not in options:
            objects = tuple(
                (
                    self._between_words(item)
                    if isinstance(item, (str, Text))
                    else item
                )
                for item in objects
            )
        super().print(*objects, **options)

    def _between_words(self, line: str | Text) -> Text:
        text = self.render_str(line) if isinstance(line, str) else line.copy()
        # A quoted command is one word here, so it can be copied as it is.
        text.plain = _QUOTED.sub(
            lambda quoted: quoted[0].replace(" ", _HELD), text.plain
        )
        # Set on the text, "ignore" still wraps, and never cuts a word; given
        # as an argument of `wrap` or `print`, it would not wrap at all.
        text.overflow = "ignore"
        folded = Text("\n").join(text.wrap(self, self.width))
        folded.plain = folded.plain.replace(_HELD, " ")
        return folded

    def input(self, prompt: str | Text = "", **options: Any) -> str:
        """Ask like `Console.input`, a question folded between words.

        Rich prints the question under the `soft_wrap` of the console, which
        stderr turns on: the terminal would then cut it inside a word.
        """
        if isinstance(prompt, Text) and self.is_terminal:
            self.print(
                _keep_choices_whole(prompt, self), end="", soft_wrap=False
            )
            prompt = ""
        return super().input(prompt, **options)

    def _render_buffer(self, buffer: Iterable[Segment]) -> str:
        return super()._render_buffer(
            (
                segment
                if segment.control
                else Segment(
                    make_control_characters_visible(
                        segment.text, keep_layout=True
                    ),
                    segment.style,
                )
            )
            for segment in buffer
        )


def _keep_choices_whole(question: Text, screen: Console) -> Text:
    """Break before "[y/n]" rather than leave "(n):" alone on a line."""
    start = question.plain.rfind("[y/n]")
    if start < 0:
        return question
    last = question.wrap(screen, screen.width)[-1].plain
    if len(last.rstrip()) >= len(question.plain[start:].rstrip()):
        return question
    head, choices = question.divide([start])
    head.rstrip()
    return Text("\n").join([head, choices])


console = _SafeConsole()
# soft_wrap keeps each error on one line when stderr is a pipe or a
# file, where Rich would otherwise hard-wrap at 80 columns and break
# paths and lists mid-sentence.
err_console = _SafeConsole(stderr=True, soft_wrap=True)


def literal(text: str, style: str = "", *, keep_layout: bool = False) -> Text:
    """Wrap third-party text in a literal `Text`: never read as markup.

    Control characters become visible, line breaks and tabs included, so a
    torrent name or a tracker message cannot start a line of its own.
    `keep_layout=True` is for a message qbit-ops composes itself. A
    literal never goes back through Rich's markup reader, so nothing
    recomposes a tag once several texts are joined.
    """
    return Text(
        make_control_characters_visible(text, keep_layout=keep_layout), style
    )


ProgressCallback = Callable[[int, int], None]

MAX_DISPLAYED_HASH_CANDIDATES = 10


def is_interactive_terminal() -> bool:
    """Report whether stderr is an interactive TTY.

    A thin seam around `err_console.is_terminal` so tests can
    monkeypatch it without depending on Rich's own detection.
    """
    return err_console.is_terminal


def output_is_a_terminal() -> bool:
    """Report whether stdout is a TTY, a seam like the ones around it."""
    return sys.stdout.isatty()


def input_is_a_terminal() -> bool:
    """Report whether stdin is a TTY, a seam like the one above.

    A hidden prompt reads the terminal even when stdin is a pipe, so a
    command expecting piped secrets would wait for them to be typed.
    """
    return sys.stdin.isatty()


class OutputFormat(StrEnum):
    """Expose the shared machine/human output formats for read commands."""

    table = "table"
    json = "json"
    jsonl = "jsonl"
    csv = "csv"


class ListFormat(StrEnum):
    """`torrents list` formats: the shared ones, plus `lines` for pickers."""

    table = "table"
    json = "json"
    jsonl = "jsonl"
    csv = "csv"
    lines = "lines"


class StatusFormat(StrEnum):
    """`status` formats: the shared ones, plus one-line outputs for bars."""

    table = "table"
    json = "json"
    jsonl = "jsonl"
    csv = "csv"
    bar = "bar"
    waybar = "waybar"
    xbar = "xbar"


_HEALTH_STYLES: dict[Health, str] = {
    Health.HEALTHY: "bold green",
    Health.WARNING: "bold yellow",
    Health.CRITICAL: "bold red",
    Health.UNAVAILABLE: "bold red",
}

_CHECK_STATUS_STYLES: dict[CheckStatus, str] = {
    CheckStatus.PASS: "bold green",
    CheckStatus.WARNING: "bold yellow",
    CheckStatus.FAIL: "bold red",
    CheckStatus.SKIPPED: "dim",
}


def progress_enabled(
    *,
    output_format: OutputFormat | ListFormat | None = None,
    quiet: bool = False,
    interactive: bool | None = None,
) -> bool:
    """Decide whether transient progress feedback should be shown.

    Takes `interactive` as a parameter so callers/tests can simulate a
    TTY or a piped stream without depending on the real console.
    `output_format=None` means "not applicable" and is treated like
    `table`. Enabled only when not `--quiet`, format is `table` or N/A,
    and stderr is an interactive terminal.
    """
    if quiet:
        return False

    if output_format is not None and output_format != OutputFormat.table:
        return False

    if interactive is None:
        interactive = err_console.is_terminal

    return interactive


@contextmanager
def transient_spinner(message: str, *, enabled: bool) -> Generator[None]:
    """Show a transient spinner on stderr for one pending operation.

    No-ops when `enabled` is False. Rich's `Console.status()` clears its
    live line on any exit path (completion, exception, `KeyboardInterrupt`),
    so nothing is left in scrollback. `message` is literal text: it can
    name a host, whose brackets are not markup.
    """
    if not enabled:
        yield
        return

    with err_console.status(literal(message), spinner="dots"):
        yield


@contextmanager
def transient_progress(
    message: str,
    *,
    total: int | None = None,
    enabled: bool,
) -> Generator[ProgressCallback]:
    """Show a transient Rich progress bar on stderr for a per-item task.

    Yields a callback usable as `advance(completed, total)`. No-ops when
    `enabled` is False. `transient=True` guarantees the bar is cleared on
    completion, an exception, or `KeyboardInterrupt`.
    """
    if not enabled:

        def _noop(_completed: int, _total: int) -> None:
            return

        yield _noop
        return

    with Progress(
        SpinnerColumn(),
        TextColumn(
            "{task.description}", style="progress.description", markup=False
        ),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=err_console,
        transient=True,
    ) as progress:
        task_id = progress.add_task(
            make_control_characters_visible(message), total=total
        )

        def _advance(completed: int, total: int) -> None:
            progress.update(task_id, completed=completed, total=total)

        yield _advance


def confirm(prompt: str) -> bool:
    """Ask a yes/no question on stderr, defaulting to No.

    Only meant to be called once the caller has already established the
    context is an interactive terminal; this does not check
    `err_console.is_terminal` itself. `prompt` is literal text: it names
    trackers, whose brackets are not markup.
    """
    return Confirm.ask(
        literal(prompt, "prompt"), console=err_console, default=False
    )


def prompt_line(label: str, *, default: str | None = None) -> str:
    """Ask for one line of input on stderr.

    Same terminal contract as `confirm()`: the caller must already have
    established the context is interactive.
    """
    if default is None:
        return Prompt.ask(literal(label, "prompt"), console=err_console)
    return Prompt.ask(
        literal(label, "prompt"), console=err_console, default=default
    )


def prompt_secret(label: str) -> str:
    """Ask for one secret on stderr, without echoing it."""
    return Prompt.ask(
        literal(label, "prompt"), console=err_console, password=True
    )


def describe_shown_filter(filters: TorrentFilter) -> str:
    """The filter as asked for, a key in a tracker host hidden."""
    return describe_torrent_filter(
        replace(
            filters,
            trackers=tuple(map(without_keys, filters.trackers)),
            trackers_excluded=tuple(
                map(without_keys, filters.trackers_excluded)
            ),
        )
    )


def print_line(message: str) -> None:
    """Print one plain line on stdout, control characters made visible.

    Neither wrapped nor highlighted, unlike `print_notice`: for a line
    that a script may read.
    """
    typer.echo(make_control_characters_visible(message))


def print_notice(message: str) -> None:
    """Print an operational result line on stdout.

    Literal text: these lines carry paths and hosts, and Rich reads
    `[...]` as markup and swallows it silently.
    """
    console.print(literal(message))


def warns_by_instance() -> bool:
    """Whether warnings are being held to be named per instance."""
    return _change is not None


def print_warning(message: str) -> None:
    """Print a non-fatal warning on stderr.

    Deliberately not routed through `print_error`: that funnel redacts
    every URL-shaped substring, which would erase the very path or host
    a warning exists to name. Literal text for the same reason as
    `print_notice`.
    """
    if _change is not None:
        _change.warned.setdefault(message, {})[_change.instance] = None
        return
    if _sections is not None:
        message = f"{_sections.instance}: {message}"
    err_console.print(
        Text.assemble(("⚠", "bold yellow"), " ", literal(message))
    )


def print_before_question(line: str) -> None:
    """Say on stderr, where the question is asked, what it is about."""
    err_console.print(literal(line))


def print_under_error(line: str) -> None:
    """Say on stderr, under an error message, what may follow it."""
    err_console.print(literal(line))


def print_unreported_wasted(unreported: bool, instance: str = "") -> None:
    """Say why a wasted bound found nothing on this server.

    Every command that takes the bound calls this with what its result
    carries.
    """
    if unreported:
        where = f"{instance}: " if instance else ""
        print_warning(
            f"{where}The wasted bound matches nothing here: this server "
            "lists no "
            "wasted data. qBittorrent lists it from 5.2."
        )


def print_left_out_for_want_of_a_value(
    figures: tuple[tuple[str, int], ...],
) -> None:
    """Say how many torrents each bound left out for having no value."""
    for bound, count in figures:
        print_warning(
            f"{count} torrent(s) left out by the {bound.replace('_', ' ')} "
            "bound: no value to compare."
        )


def print_cancelled() -> None:
    console.print("Operation cancelled.")


def print_how_to_apply() -> None:
    console.print("Nothing was changed. Run again with --no-dry-run to apply.")


def print_applied() -> None:
    console.print("[bold green]Applied.[/bold green]")


def print_error(message: str, *, keep_layout: bool = False) -> None:
    """Print an error message on stderr, styled consistently.

    The single rendering funnel for every command's error output, so it
    runs `hide_magnets` and `sanitize_tracker_text` unconditionally: an
    upstream exception may embed a tracker announce URL, a magnet link or
    credentials, and callers should not each have to remember to sanitize
    before calling this. Literal
    text for the same reason as `print_notice`: the message can itself
    embed third-party text (a torrent name, a tracker message) that must
    not be interpreted as markup.

    Strict by default: line breaks and tabs become visible too, so a
    server text cannot forge a line. `keep_layout=True` is for a message
    qbit-ops composes itself on several lines, whose third-party parts
    are already neutralized at composition.
    """
    message = hide_magnets(message)
    err_console.print(
        Text.assemble(
            ("✗ ERROR", "bold red"),
            " ",
            literal(sanitize_tracker_text(message), keep_layout=keep_layout),
        )
    )


def print_ambiguous_hash_error(
    value: str,
    candidates: tuple[ResolvedTorrent, ...],
) -> None:
    """Print an actionable ambiguous-hash-prefix error on stderr."""
    err_console.print(
        Text.assemble(
            ("✗ ERROR", "bold red"),
            " Hash prefix '",
            literal(value),
            "' matches multiple torrents.",
        )
    )
    err_console.print()

    displayed = candidates[:MAX_DISPLAYED_HASH_CANDIDATES]
    for candidate in displayed:
        err_console.print(
            Text.assemble(
                "  ",
                literal(candidate.hash[:12]),
                "…  ",
                literal(shown_name(candidate.name)),
            )
        )

    remaining = len(candidates) - len(displayed)
    if remaining > 0:
        err_console.print(literal(f"  … and {remaining} more."))

    err_console.print()
    err_console.print("Use a longer prefix.")


_MUTATION_STATUS_LABELS: dict[MutationStatus, tuple[str, str]] = {
    MutationStatus.PREVIEW: ("PREVIEW (dry-run)", "yellow"),
    MutationStatus.APPLIED: ("APPLIED", "bold green"),
    MutationStatus.INCOMPLETE: ("INCOMPLETE", "bold red"),
    MutationStatus.CANCELLED: ("CANCELLED", "bold red"),
    MutationStatus.NO_MATCH: ("NO_MATCH", "yellow"),
    MutationStatus.NO_CHANGES: ("NO_CHANGES", "cyan"),
}


_WRITTEN_STATUSES = (MutationStatus.APPLIED, MutationStatus.INCOMPLETE)

# Row key -> (label once written, label otherwise). Any other key is shown
# with its underscores as spaces.
_SUMMARY_LABELS: dict[str, tuple[str, str]] = {
    "modified": ("modified", "would modify"),
    "category_created": ("category created", "would create category"),
    "removed_urls": ("removed URLs", "would remove URLs"),
    "replaced_urls": ("replaced URLs", "would replace URLs"),
}


def _summary_value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "-"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "(none)"
    return str(value)


def _build_summary_table(
    rows: dict[str, Any],
    title: str = "Summary",
    *,
    path_labels: bool = False,
) -> Table:
    """Build a two-column summary table, highlighting the mutation status.

    A `"status"` key, if present, must be a `MutationStatus`; it is
    rendered as a distinct final row instead of a raw field so
    `NO_MATCH`/`NO_CHANGES` can never be confused with `APPLIED`. `title`
    and every value are literal text: both can carry third-party text (a
    torrent name in the title, a tracker message in a value) that must
    not be interpreted as markup. With `path_labels`, the keys are paths,
    shown whole and as they are.
    """
    table = Table(
        title=literal(title, "table.title"),
        show_header=False,
        box=None,
        padding=(0, 1, 0, 0),
    )
    table.add_column(
        style="bold cyan", overflow="fold" if path_labels else "ellipsis"
    )
    table.add_column(overflow="fold")

    if _sections is not None:
        rows = {"instance": _sections.instance, **rows}
    status = rows.get("status")
    written = status in _WRITTEN_STATUSES
    for key, value in rows.items():
        if key == "status":
            continue
        plain = key if path_labels else key.replace("_", " ")
        done, pending = _SUMMARY_LABELS.get(key, (plain, plain))
        label = done if written else pending
        table.add_row(literal(label), literal(_summary_value(value)))

    if status is not None:
        # Assembled: the style covers the words, not the cell padding.
        table.add_row(
            "status",
            Text.assemble(literal(*_MUTATION_STATUS_LABELS[status])),
        )

    return table


def print_summary(rows: dict[str, Any], title: str = "Summary") -> None:
    console.print(_build_summary_table(rows, title))


# Below it, one more column would cut the values already shown.
_SEEDS_COLUMN_MIN_WIDTH = 120
_WASTED_COLUMN_MIN_WIDTH = 140
# A shorter name or text no longer says what it names.
_READABLE_TEXT_WIDTH = 10
# Free text, which gives way so that a hash and the short values stay whole.
# Every other column holds a short value, which is never cut.
_TEXT_COLUMNS = frozenset(
    {
        "Name",
        "Category",
        "Trackers Added",
        "Trackers Removed",
        # The changed categories and tags of `backup diff`.
        "Baseline",
        "Target",
        "Tags Added",
        "Tags Removed",
    }
)
# Text that wraps between words, wide enough for its longest one within reason.
_PHRASE_COLUMNS = frozenset({"Info", "Detail", "Matching Endpoints"})
_LONG_WORD_WIDTH = 20


def _longest(texts: Iterable[str]) -> int:
    return max(map(cell_len, texts), default=0)


def _lines(cell: str | list[str]) -> list[str]:
    return [cell] if isinstance(cell, str) else cell


def _hash_under_name(
    columns: list[str],
    row: Sequence[str | list[str]],
    width: int,
    *,
    cut: bool,
) -> list[str | list[str]]:
    """The row with its hash, folded to `width`, under its name, which is
    cut to it with `cut`."""
    at = columns.index("Name")
    (torrent_hash,) = _lines(row[at + 1])
    folded = [
        torrent_hash[start : start + width]
        for start in range(0, len(torrent_hash), width)
    ]
    names = [literal(line) for line in _lines(row[at]) if line]
    if cut:
        for name in names:
            name.truncate(width, overflow="ellipsis")
    shown = [name.plain for name in names]
    return [*row[:at], [*shown, *folded], *row[at + 2 :]]


def _fit(
    table: Table,
    widths: dict[str, int],
    floors: dict[str, int],
    hash_width: int,
) -> tuple[int, bool]:
    """Fit a table to the terminal without cutting a short value.

    `widths` is what each column needs, `floors` what each text column can
    do with. With `hash_width`, the name stands over its hash: its column
    takes what the others leave, and the other texts give way before the
    hash folds. Returns the width of that column, 0 without one, and whether
    even that is too wide. Rich shares the rest out among the texts.
    """
    stacked, short = 0, False
    needed = sum(widths.values())
    if hash_width:
        needed += hash_width - widths["Name"]
    borders = 3 * len(widths) + 1
    if needed + borders > console.width:
        table.box, table.pad_edge, table.padding = None, False, (0, 1, 0, 0)
        borders = len(widths) - 1
    for column, name in zip(table.columns, widths, strict=True):
        column.no_wrap = bool(floors) and name not in floors
        if hash_width and name == "Name":
            room = console.width - borders - sum(widths.values()) + widths[name]
            spared = sum(
                widths[text] - floor
                for text, floor in floors.items()
                if text != name
            )
            column.width = stacked = max(
                min(room, widths[name]),
                min(room + spared, hash_width),
                _READABLE_TEXT_WIDTH,
            )
            short = stacked > room + spared
            if short:
                # Rich narrows it further: a hash folds, it is never cut.
                column.overflow = "fold"
    return stacked, short


#: What hides an announce key in the columns where a server may put one.
#: JSON and CSV keep the values as they are.
_KEYLESS: dict[str, Callable[[str], str]] = {
    "Name": shown_name,
    "Tracker": without_keys,
    "Trackers Added": without_keys,
    "Trackers Removed": without_keys,
}


def print_table(
    title: str,
    columns: list[str],
    rows: Sequence[Sequence[str | list[str]]],
    *,
    fold_columns: Collection[str] = (),
) -> None:
    """Print a simple Rich table.

    A table too wide for the terminal loses its borders, then its texts give
    way: a short value (a state, a size, a time) stays whole. A "Hash"
    column, always right after "Name", then goes under the name, whole and
    copyable, and folds only when its line does not fit either: a name keeps
    `_READABLE_TEXT_WIDTH` characters at least. `fold_columns` names other
    columns that wrap instead of being cut with an ellipsis.
    Cell values and the title are literal text: a torrent name is
    third-party text and must not be interpreted as markup. A cell given
    as a list is one line per item: each item is made literal, then the
    items are joined with qbit-ops's own line break. No announce key is
    shown, in a name nor in a tracker host.
    """
    hiders = [_KEYLESS.get(column, str) for column in columns]
    rows = [
        [
            hide(cell) if isinstance(cell, str) else list(map(hide, cell))
            for hide, cell in zip(hiders, row, strict=True)
        ]
        for row in rows
    ]
    section = _sections or _change
    if section is not None:
        columns = ["Instance", *columns]
        rows = [[section.instance, *row] for row in rows]
    texts = {
        column: [
            column,
            *(
                make_control_characters_visible(line)
                for row in rows
                for line in _lines(row[index])
            ),
        ]
        for index, column in enumerate(columns)
    }
    widths = {column: _longest(lines) for column, lines in texts.items()}
    hash_width = 0
    if sum(widths.values()) + len(widths) - 1 > console.width:
        hash_width = widths.pop("Hash", 0)
    if hash_width:
        widths["Name"] = max(widths["Name"], hash_width)

    folded = {"Hash", *_PHRASE_COLUMNS, *fold_columns}
    table = Table(title=literal(title, "table.title"), show_lines=False)
    for column in widths:
        table.add_column(
            (
                Text("Name\nHash")
                if hash_width and column == "Name"
                else literal(column)
            ),
            overflow="fold" if column in folded else "ellipsis",
        )
    floors = {
        column: min(width, _READABLE_TEXT_WIDTH)
        for column, width in widths.items()
        if column in _TEXT_COLUMNS or column in folded
    }
    for column in _PHRASE_COLUMNS & floors.keys():
        words = (word for line in texts[column] for word in line.split())
        floors[column] = max(
            floors[column], min(_longest(words), _LONG_WORD_WIDTH)
        )
    stacked, short = _fit(table, widths, floors, hash_width)
    if stacked:
        rows = [
            _hash_under_name(columns, row, stacked, cut=short) for row in rows
        ]

    cells = [
        [
            (
                literal(cell)
                if isinstance(cell, str)
                else Text("\n").join(literal(line) for line in cell)
            )
            for cell in row
        ]
        for row in rows
    ]
    for row_cells in cells:
        table.add_row(*row_cells)

    console.print(table)


def format_duration(seconds: int) -> str:
    """Format a duration with the two most significant units, e.g. '47d 6h'.

    `format_exact_duration` cut to two components for the screen, so a
    rendered label can be typed back as `--seeded-for 47d` or
    `--seeded-for "47d 6h"`; what was cut off is not recovered.
    """
    written = format_exact_duration(max(seconds, 0))
    return " ".join(written.split()[:2])


# Conventional display lengths, fixed here so the rendering never
# implies a calendar. A cumulative total spans no real months, so no
# real month length applies to it.
_YEAR_SECONDS = 365 * 86400
_MONTH_SECONDS = 30 * 86400

_CUMULATIVE_UNITS: tuple[tuple[str, int], ...] = (
    ("y", _YEAR_SECONDS),
    ("mo", _MONTH_SECONDS),
    ("d", 86400),
    ("h", 3600),
)


def format_cumulative_duration(seconds: int) -> str:
    """Format a summed duration compactly, e.g. '429y 5mo'.

    Reserved for totals: a value nobody retypes, so it can use `y`/`mo`
    units `format_duration` doesn't -- `1y` = 365 days, `1mo` = 30 days
    by convention (see `docs/reference/status-and-reports.md`).
    """
    remaining = max(seconds, 0)
    parts: list[str] = []

    for label, unit_seconds in _CUMULATIVE_UNITS:
        amount, remaining = divmod(remaining, unit_seconds)
        if amount:
            parts.append(f"{amount}{label}")
        if len(parts) == 2:
            break

    return " ".join(parts) if parts else format_duration(seconds)


def _format_percentage(value: float) -> str:
    return format_percentage(value, 1)


@dataclass(frozen=True)
class WatchRenderContext:
    """Presentation-only context for one `status --watch` table refresh.

    Deliberately not part of `StatusSnapshot`: refresh interval and
    iteration count are watch-loop bookkeeping, not part of the
    one-shot status model.
    """

    interval: float
    iteration: int


def build_status_renderable(
    snapshot: StatusSnapshot,
    *,
    watch: WatchRenderContext | None = None,
) -> RenderableType:
    """Build the status view as a single Rich renderable.

    Shared by `render_status_table()` and `live_status_display()` so
    both render identically from the same `StatusSnapshot`.
    """
    parts: list[RenderableType] = [
        Text.assemble(
            literal("qbit-ops", "bold"),
            " · ",
            literal(snapshot.health.value, _HEALTH_STYLES[snapshot.health]),
        )
    ]

    if watch is not None:
        refreshed_at = snapshot.generated_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        parts.append(
            literal(
                f"watching · refresh every {watch.interval:g}s · "
                f"iteration {watch.iteration} · "
                f"last refresh {refreshed_at}",
                "dim",
            )
        )

    parts.append("")
    parts.append(
        _build_summary_table(
            {
                "Version": snapshot.qbittorrent_version or "unknown",
                "API": snapshot.api_version or "unknown",
                "Connected": "yes" if snapshot.connected else "no",
            },
            title="qBittorrent",
        )
    )

    transfer_rows: dict[str, Any] = {
        "Total": snapshot.counts.total,
        "Downloading": snapshot.counts.downloading,
        "Seeding": snapshot.counts.seeding,
        "Completed": snapshot.counts.completed,
        "Stalled": snapshot.counts.stalled,
        "Checking": snapshot.counts.checking,
        "Errors": snapshot.counts.errored,
    }
    if snapshot.counts.unknown:
        transfer_rows["Unknown"] = snapshot.counts.unknown
    rate_rows = {
        "Download": format_byte_rate(snapshot.rates.download_bytes_per_second),
        "Upload": format_byte_rate(snapshot.rates.upload_bytes_per_second),
        "Wasted this session": _format_wasted(snapshot.total_wasted_session),
    }
    if not snapshot.connected:
        # Nothing was read: the zeros of the model are not measures.
        transfer_rows = dict.fromkeys(transfer_rows, "unavailable")
        rate_rows = dict.fromkeys(rate_rows, "unavailable")
    # Shown only when reported: before Web API 2.16.0 there is nothing to show.
    queued = snapshot.load.queued_tracker_announces
    if queued is not None:
        rate_rows["Tracker announces queued"] = str(queued)
    latency = snapshot.load.request_latency_microseconds
    if latency is not None:
        rate_rows["Disk read latency"] = f"{latency / 1000:.1f} ms"
    parts.append(_build_summary_table(transfer_rows, title="Transfers"))
    parts.append(_build_summary_table(rate_rows, title="Rates"))

    # Above the disks: their list can be taller than a watched screen.
    # Without a connection, `status` has already written the failure to
    # stderr; a watch writes nothing there.
    if snapshot.alerts and (snapshot.connected or watch is not None):
        parts.append("")
        parts.append("[bold]Alerts[/bold]")
        for alert in snapshot.alerts:
            parts.append(Text.assemble("  ", literal(alert.message)))
        if snapshot.disks:
            parts.append("")

    if snapshot.disks:
        disk_rows = {
            disk.path: (
                "unavailable"
                if disk.free_bytes is None
                else f"{format_bytes(disk.free_bytes)} free"
            )
            for disk in snapshot.disks
            if not disk.over_limit
        }
        parts.append(
            _build_summary_table(disk_rows, title="Disks", path_labels=True)
        )
        unread = sum(disk.over_limit for disk in snapshot.disks)
        if unread:
            paths = "path" if unread == 1 else "paths"
            parts.append(literal(f"{unread} more save {paths} not read"))

    return Group(*parts)


def render_status_table(snapshot: StatusSnapshot) -> None:
    console.print(build_status_renderable(snapshot))


@contextmanager
def live_status_display() -> (
    Generator[Callable[[StatusSnapshot, WatchRenderContext], None]]
):
    """Show a persistent, in-place status display for `status --watch`.

    Uses Rich `Live` with `screen=False` -- no full-screen alternate
    buffer -- so the terminal stays scrollable; each refresh replaces
    the previous render in place instead of appending to scrollback.
    `Live.__exit__` always restores cursor/terminal state, on normal
    completion, an exception, or `KeyboardInterrupt`.
    """
    with Live(
        console=console,
        screen=False,
        transient=False,
        auto_refresh=False,
    ) as live:

        def _update(
            snapshot: StatusSnapshot,
            watch: WatchRenderContext,
        ) -> None:
            live.update(build_status_renderable(snapshot, watch=watch))
            live.refresh()

        yield _update


def render_status(
    snapshot: StatusSnapshot,
    output_format: OutputFormat,
) -> None:
    if output_format == OutputFormat.table:
        render_status_table(snapshot)
        return

    if output_format == OutputFormat.json:
        print_json_output(snapshot_to_json_dict(snapshot))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(snapshot_to_json_dict(snapshot))
        return

    print_csv_rows(["section", "key", "value"], snapshot_to_csv_rows(snapshot))


def emit_status_jsonl(snapshot: StatusSnapshot) -> None:
    """Emit one status snapshot as a single, immediately flushed JSONL line."""
    typer.echo(json.dumps(snapshot_to_json_dict(snapshot), sort_keys=True))
    sys.stdout.flush()


_XBAR_ALERT = " | color=red"
_XBAR_OPEN = "Open qbit-ops | shell=qbit-ops param1=tui terminal=true"


def print_status_line(
    glance: StatusGlance | None, output_format: StatusFormat
) -> None:
    """Write `status` for a bar; `None` is the fixed offline line.

    Only numbers and fixed words go in, so no format has to escape a
    server's text.
    """
    if glance is None:
        line, state = "offline", "offline"
        details = ["offline"]
    else:
        download = format_byte_rate(glance.rates.download_bytes_per_second)
        upload = format_byte_rate(glance.rates.upload_bytes_per_second)
        line = (
            f"↓ {download} ↑ {upload}, active {glance.active}, "
            f"errors {glance.errored}"
        )
        state = glance.health.value
        details = [
            f"Download: {download}",
            f"Upload: {upload}",
            f"Active: {glance.active}",
            f"Errors: {glance.errored}",
        ]

    if output_format == StatusFormat.waybar:
        typer.echo(
            json.dumps(
                {"text": line, "tooltip": "\n".join(details), "class": state}
            )
        )
        return

    if output_format == StatusFormat.bar:
        print_line(line)
        return

    alert = _XBAR_ALERT if glance is None or glance.errored else ""
    print_line(line + alert)
    print_line("---")
    for detail in [] if glance is None else details:
        print_line(detail)
    print_line(_XBAR_OPEN)


def render_doctor_table(report: DoctorReport) -> None:
    """Render a doctor report as one table per section, grouped in order.

    Sections are grouped in the order their checks first appear in
    `report.checks` rather than by iterating a set or dict, so table
    order never depends on hashing.
    """
    console.print(
        Text.assemble(
            literal("qbit-ops doctor", "bold"),
            " · ",
            literal(
                report.overall_status.value,
                _CHECK_STATUS_STYLES[report.overall_status],
            ),
        )
    )
    console.print()

    sections: list[str] = []
    for check in report.checks:
        if check.section not in sections:
            sections.append(check.section)

    for section in sections:
        table = Table(
            title=literal(section.capitalize(), "table.title"),
            show_lines=False,
        )
        table.add_column("Code")
        table.add_column("Status")
        # A path is one word, to be read whole: fold it rather than cut it.
        table.add_column("Message", overflow="fold")
        table.add_column("Remediation", overflow="fold")

        for check in report.checks:
            if check.section != section:
                continue
            table.add_row(
                literal(check.code),
                Text.assemble(
                    literal(
                        check.status.value, _CHECK_STATUS_STYLES[check.status]
                    )
                ),
                literal(check.message),
                literal(check.remediation or ""),
            )

        console.print(table)


def render_doctor_report(
    report: DoctorReport,
    output_format: OutputFormat,
) -> None:
    if output_format == OutputFormat.table:
        render_doctor_table(report)
        return

    if output_format == OutputFormat.json:
        print_json_output(doctor_report_to_json_dict(report))
        return

    if output_format == OutputFormat.jsonl:
        # One document per invocation, like every other command's jsonl,
        # not one line per check.
        typer.echo(
            json.dumps(doctor_report_to_json_dict(report), sort_keys=True)
        )
        return

    print_csv_rows(
        ["section", "code", "status", "message", "detail", "remediation"],
        doctor_report_to_csv_rows(report),
    )


UNAVAILABLE_VERSION_LABEL = "unavailable"

_VERSION_ROW_LABELS: tuple[tuple[str, str], ...] = (
    ("qbit-ops", "qbit_ops"),
    ("Python", "python"),
    ("qBittorrent", "qbittorrent"),
    ("Web API", "web_api"),
)


def version_summary_rows(report: VersionReport) -> dict[str, str]:
    """Build the table rows, `unavailable` standing for a `null` version.

    Tests `is None`, not truthiness, so the table and json/jsonl always
    agree on which versions are unavailable.
    """
    payload = version_report_to_json_dict(report)
    return {
        label: (
            UNAVAILABLE_VERSION_LABEL
            if payload[key] is None
            else str(payload[key])
        )
        for label, key in _VERSION_ROW_LABELS
    }


def render_version_report(
    report: VersionReport,
    output_format: OutputFormat,
) -> None:
    """Render a version report in the requested format.

    `csv` never reaches here: `validate_format_support("version", ...)`
    rejects it first (see `qbit_ops.cli.validation.FORMAT_SUPPORT`).
    """
    if output_format == OutputFormat.json:
        print_json_output(version_report_to_json_dict(report))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(version_report_to_json_dict(report))
        return

    print_summary(version_summary_rows(report), title="Versions")


_EXPLANATION_SEVERITY_STYLES: dict[ExplanationSeverity, str] = {
    ExplanationSeverity.INFO: "bold green",
    ExplanationSeverity.WARNING: "bold yellow",
    ExplanationSeverity.CRITICAL: "bold red",
    ExplanationSeverity.UNKNOWN: "dim",
}


_CONTEXT_EVIDENCE = frozenset(
    {"name", "state", "progress", "download_rate", "upload_rate", "category"}
)


def _without_its_keys(report: ExplanationReport) -> ExplanationReport:
    """`report` without the announce key that its torrent name or a tracker
    host may hold, nor a command that would carry one."""
    held: dict[str, str] = {}
    if report.target_type == "tracker":
        held[report.target_identity] = without_keys(report.target_identity)
    for finding in report.findings:
        for item in finding.evidence:
            hide = {"name": shown_name, "tracker": without_keys}.get(item.code)
            if hide is not None:
                held[str(item.value)] = hide(str(item.value))
    held = {text: said for text, said in held.items() if text != said}
    if not held:
        return report

    def shown(text: str) -> str:
        for value, said in held.items():
            text = text.replace(value, said)
        return text

    return replace(
        report,
        target_identity=shown(report.target_identity),
        summary=shown(report.summary),
        findings=tuple(
            replace(
                finding,
                explanation=shown(finding.explanation),
                evidence=tuple(
                    (
                        replace(item, value=shown(str(item.value)))
                        if item.code in ("name", "tracker")
                        else item
                    )
                    for item in finding.evidence
                ),
                next_commands=tuple(
                    command
                    for command in finding.next_commands
                    if not any(value in command for value in held)
                ),
            )
            for finding in report.findings
        ),
    )


def _render_torrent_explanation(report: ExplanationReport) -> None:
    """Print the sentence first, its proof, then the one command to try."""
    for finding in report.findings:
        console.print(literal(finding.explanation))

        proof = [
            item
            for item in finding.evidence
            if item.code not in _CONTEXT_EVIDENCE
        ]
        if proof:
            console.print()
            for item in proof:
                console.print(
                    Text.assemble(
                        "  ",
                        literal(item.label.ljust(20)),
                        " ",
                        literal(format_evidence_value(item)),
                    )
                )

        for limitation in finding.limitations:
            console.print(Text.assemble("  ", literal(limitation)))

        for command in finding.next_commands:
            console.print()
            print_line(f"  Next  {command}")  # a wrap would cut it


def render_explanation(report: ExplanationReport) -> None:
    """Render an explanation report as a concise, terminal-friendly narrative.

    Deliberately not a table: a narrative report has no stable tabular
    shape, so this builds its own structured text layout instead.
    """
    report = _without_its_keys(report)
    if report.target_type == "torrent":
        _render_torrent_explanation(report)
        return

    style = _EXPLANATION_SEVERITY_STYLES[report.overall_severity]
    console.print(
        Text.assemble(
            literal(report.target_type.capitalize(), "bold"),
            " · ",
            literal(report.target_identity),
        )
    )
    console.print(
        Text.assemble(
            "Severity · ",
            literal(report.overall_severity.value, style),
        )
    )
    # A single-finding report's summary is, by construction
    # (`qbit_core.features.explain.build_torrent_explanation`), the
    # finding's own `explanation` -- printing both shows the same
    # sentence twice.
    if not report.findings or report.summary != report.findings[0].explanation:
        console.print()
        console.print("[bold]Summary[/bold]")
        console.print(literal(report.summary))

    for finding in report.findings:
        console.print()
        finding_style = _EXPLANATION_SEVERITY_STYLES[finding.severity]
        console.print(
            Text.assemble(
                literal(finding.severity.value.upper(), finding_style),
                " · ",
                literal(finding.title, "bold"),
            )
        )
        console.print(Text.assemble("  ", literal(finding.explanation)))

        if finding.evidence:
            console.print("  [bold]Evidence[/bold]")
            for item in finding.evidence:
                console.print(
                    Text.assemble(
                        "    ",
                        literal(item.label.ljust(20)),
                        " ",
                        literal(format_evidence_value(item)),
                    )
                )

        if finding.limitations:
            console.print("  [bold]Limitations[/bold]")
            for limitation in finding.limitations:
                console.print(Text.assemble("    ", literal(limitation)))

        if finding.next_commands:
            console.print("  [bold]Consider[/bold]")
            for command in finding.next_commands:
                print_line(f"    {command}")


def render_explanation_report(
    report: ExplanationReport,
    output_format: OutputFormat,
) -> None:
    """Render an explanation report in the requested format."""
    if output_format == OutputFormat.json:
        print_json_output(explanation_report_to_dict(report))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(explanation_report_to_dict(report))
        return

    render_explanation(report)


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _neutralise_csv_cell(cell: str) -> str:
    """Prefix a cell a spreadsheet would run as a formula; numbers are kept."""
    if not cell.startswith(_CSV_FORMULA_PREFIXES):
        return cell
    try:
        float(cell)
    except ValueError:
        return "'" + cell
    return cell


def print_csv_rows(fieldnames: list[str], rows: list[tuple[str, ...]]) -> None:
    """Print rows as CSV with a stable header, free of Rich formatting.

    Torrent names and tracker URLs come from the swarm: cells that start like
    a formula are prefixed with `'` so a spreadsheet shows them as text.

    A terminal reads control characters as commands, so they are shown there;
    a pipe or a file receives the bytes, lone surrogates excepted.
    """
    shown = (
        make_control_characters_visible
        if output_is_a_terminal()
        else spell_out_surrogates
    )
    header = True
    if _sections is not None:
        fieldnames = [*fieldnames, "instance"]
        rows = [(*row, _sections.instance) for row in rows]
        header = not _sections.csv_header_written
        _sections.csv_header_written = True
    buffer = io.StringIO()
    # Cells are neutralised by hand below, which defusedcsv would also do.
    # nosemgrep: use-defusedcsv
    writer = csv.writer(buffer, lineterminator="\n")
    if header:
        writer.writerow(fieldnames)
    writer.writerows(
        tuple(shown(_neutralise_csv_cell(cell)) for cell in row) for row in rows
    )
    # `color=True` keeps click from stripping colour sequences out of a pipe.
    typer.echo(buffer.getvalue(), nl=False, color=True)


@dataclass
class _InstanceSections:
    """One output made of a report per instance."""

    instance: str = ""
    documents: list[dict[str, Any]] = field(default_factory=list)
    csv_header_written: bool = False


_sections: _InstanceSections | None = None


@dataclass
class _ChangeOfSeveral:
    """The output of one change over several instances."""

    instance: str = ""
    # Each warning, and the instances it was said about, in order.
    warned: dict[str, dict[str, None]] = field(default_factory=dict)


_change: _ChangeOfSeveral | None = None


@contextmanager
def change_of_several(
    names: Sequence[str],
) -> Generator[Callable[[str], None]]:
    """Until the block ends, a table says the instance named last, and
    warnings are held. They are said on the way out: once when all `names`
    raised the same one, else under the name of each instance that did."""
    global _change
    change = _change = _ChangeOfSeveral()

    def _start(name: str) -> None:
        change.instance = name

    try:
        yield _start
    finally:
        _change = None
        for message, about in change.warned.items():
            # A warning that opens with a count is that of one instance.
            if len(about) == len(names) and not message[:1].isdigit():
                print_warning(message)
                continue
            for name in about:
                print_warning(f"{name}: {message}")


def _in_section(payload: Any) -> dict[str, Any]:
    """A report under its instance: apart, a report has keys of its own."""
    assert _sections is not None
    return {"instance": _sections.instance, "read": True, "report": payload}


@contextmanager
def instance_sections(
    output_format: OutputFormat, unread: Sequence[str]
) -> Generator[Callable[[str], None]]:
    """Several reports in one output, each under the instance named last.

    Every table says the instance, CSV keeps one header, and JSON is one
    document. The machine formats also list the instances left unread.
    """
    global _sections
    sections = _sections = _InstanceSections()

    def _start(name: str) -> None:
        sections.instance = name
        if output_format == OutputFormat.table:
            print_line(f"Instance: {name}")

    try:
        yield _start
    finally:
        _sections = None
    missing = [{"instance": name, "read": False} for name in unread]
    if output_format == OutputFormat.json:
        print_json_output({"instances": sections.documents + missing})
    elif output_format == OutputFormat.jsonl:
        for payload in missing:
            print_jsonl_output(payload)


def print_json_output(payload: Any) -> None:
    if _sections is not None:
        _sections.documents.append(_in_section(payload))
        return
    typer.echo(json.dumps(payload, indent=2, sort_keys=True))


def print_jsonl_output(payload: Any) -> None:
    """Print exactly one compact JSON document, followed by a newline."""
    if _sections is not None:
        payload = _in_section(payload)
    typer.echo(json.dumps(payload, sort_keys=True))


def _torrent_audit_row(
    torrent: dict[str, Any],
    *,
    tracker_count_field: str = "tracker_count",
    include_tracker_count: bool = True,
) -> list[str]:
    """Build one torrent audit table row.

    `include_tracker_count=False` omits the trailing column entirely
    rather than rendering a placeholder: "not collected" is a property
    of the whole table, not of one cell, so a bare `-` would read too
    easily as "zero trackers" instead of "not measured".
    """
    row = [
        torrent["name"],
        torrent["hash"],
        torrent.get("category", "(uncategorized)"),
        torrent["state"],
        _format_percentage(torrent["progress"]),
        f"{torrent['ratio']:.2f}",
    ]
    if include_tracker_count:
        row.append(str(torrent[tracker_count_field]))
    return row


TORRENT_CSV_FIELDNAMES = [
    "name",
    "hash",
    "category",
    "state",
    "progress",
    "ratio",
    "tracker_count",
]


def _torrent_csv_row(
    torrent: dict[str, Any],
    *,
    tracker_count_field: str = "tracker_count",
) -> tuple[str, ...]:
    """Build one torrent CSV row with numeric fields left unformatted."""
    tracker_count = torrent.get(tracker_count_field)
    return (
        torrent["name"],
        torrent["hash"],
        torrent.get("category", "(uncategorized)"),
        torrent["state"],
        str(torrent["progress"]),
        str(torrent["ratio"]),
        "" if tracker_count is None else str(tracker_count),
    )


def format_endpoint_summary(endpoint: dict[str, Any]) -> str:
    """Render one `trackers inspect` matching endpoint as a safe summary line.

    Built entirely from `SafeTrackerIdentity`/`TrackerHealth` fields --
    never a full announce URL, path value, or query value.
    """
    parts = [endpoint["health"]]
    if not endpoint["enabled"]:
        parts.append("disabled")
    if endpoint["scheme"]:
        parts.append(endpoint["scheme"])
    if endpoint["path_shape"]:
        parts.append(f"path={endpoint['path_shape']}")
    if endpoint["query_keys"]:
        parts.append(f"query={','.join(endpoint['query_keys'])}")
    if endpoint["message"]:
        parts.append(f"msg={endpoint['message']}")
    return " ".join(parts)


def torrent_csv_row(
    torrent: dict[str, Any],
    *,
    tracker_count_field: str = "tracker_count",
) -> tuple[str, ...]:
    return _torrent_csv_row(torrent, tracker_count_field=tracker_count_field)


def torrent_audit_row(
    torrent: dict[str, Any],
    *,
    tracker_count_field: str = "tracker_count",
    include_tracker_count: bool = True,
) -> list[str]:
    return _torrent_audit_row(
        torrent,
        tracker_count_field=tracker_count_field,
        include_tracker_count=include_tracker_count,
    )


def torrent_snapshot_to_dict(
    snapshot: TorrentSnapshot,
    *,
    tracker_count: int | None,
) -> dict[str, Any]:
    """Convert a `TorrentSnapshot` into a JSON/CSV/table-ready dict.

    `tracker_count=None` means no tracker inspection ran, distinct from
    `0` (inspected, no active tracker). `download_rate`/`upload_rate`
    and `download_limit`/`upload_limit` are dropped before the
    `table`/`csv` renderers, kept only in `json`/`jsonl`: a library is
    overwhelmingly unlimited, so two columns of zeros would crowd out
    the ones an operator reads.

    `tags` joins `json`/`jsonl` for a sharper reason than crowding:
    `torrents list --tag`/`--tag-all`/`--exclude-tag` already filter on
    it, so a caller who filtered on a field could not read it back in
    the result -- trusting the filter instead of verifying it. Table
    and CSV stay as they were: a tag list is unbounded width, same call
    as the rate/limit columns above, and nothing filters on it there
    that a row would need to prove.
    """
    return {
        "hash": snapshot.hash,
        "name": snapshot.name,
        "category": format_category_label(snapshot.category),
        "state": snapshot.state,
        "size": snapshot.size,
        "progress": snapshot.progress,
        "ratio": snapshot.ratio,
        "swarm_seeds": snapshot.swarm_seeds,
        "wasted": snapshot.wasted,
        "tracker_count": tracker_count,
        "download_rate": snapshot.download_rate,
        "upload_rate": snapshot.upload_rate,
        "download_limit": snapshot.download_limit,
        "upload_limit": snapshot.upload_limit,
        "tags": list(snapshot.tags),
    }


def at_instance(torrent_hash: str, instance: str) -> str:
    """The key of a torrent in a list read from several instances: a torrent
    is its instance and its hash."""
    return f"{torrent_hash}/{instance}"


def _with_instances(rows: list[dict[str, Any]]) -> None:
    """Split each `at_instance` key of `rows` into hash and instance."""
    for row in rows:
        row["hash"], row["instance"] = row["hash"].rsplit("/", 1)


def _print_listed_csv(
    fields: Sequence[str],
    lines: list[tuple[str, ...]],
    listed: list[dict[str, Any]],
    *,
    several: bool,
) -> None:
    """CSV with one line per item of `listed`, its instance last when they
    come from several."""
    if several:
        fields = [*fields, "instance"]
        lines = [
            (*line, row["instance"])
            for line, row in zip(lines, listed, strict=True)
        ]
    print_csv_rows(list(fields), lines)


def _add_metric_columns(
    columns: list[str],
    rows: list[list[str]],
    torrents: list[dict[str, Any]],
    *,
    seeds: bool,
    wasted: bool,
) -> None:
    """`Seeds` and `Wasted`, each when asked for or the terminal is wide."""
    if seeds or console.width >= _SEEDS_COLUMN_MIN_WIDTH:
        columns.append("Seeds")
        for row, torrent in zip(rows, torrents, strict=True):
            count = torrent["swarm_seeds"]
            row.append(UNKNOWN_METRIC_LABEL if count is None else str(count))
    if wasted or console.width >= _WASTED_COLUMN_MIN_WIDTH:
        columns.append("Wasted")
        for row, torrent in zip(rows, torrents, strict=True):
            row.append(_format_wasted(torrent["wasted"]))


#: The fields `torrents list` sorts by that no other column shows.
_SORTED_COLUMNS: dict[
    TorrentSortField | None, tuple[str, Callable[[TorrentSnapshot], str]]
] = {
    TorrentSortField.SIZE: (
        "Size",
        lambda torrent: _format_optional_bytes(torrent.size),
    ),
    TorrentSortField.ADDED_ON: (
        "Added",
        lambda torrent: _format_optional_date(torrent.added_at),
    ),
    TorrentSortField.SEEDING_TIME: (
        "Seeded",
        lambda torrent: (
            UNKNOWN_METRIC_LABEL
            if torrent.seeding_time is None
            else format_duration(torrent.seeding_time)
        ),
    ),
    TorrentSortField.DOWN: (
        "Down",
        lambda torrent: format_byte_rate(torrent.download_rate),
    ),
    TorrentSortField.UP: (
        "Up",
        lambda torrent: format_byte_rate(torrent.upload_rate),
    ),
}


def _add_freed_column(
    columns: list[str],
    rows: list[list[str]],
    freed: FreedEstimate,
    keys: Sequence[str],
) -> None:
    columns.append("Frees")
    for row, key in zip(rows, keys, strict=True):
        size = _format_optional_bytes(freed.freed.get(key))
        row.append(f"≥ {size}" if key in freed.at_least else size)


def print_torrent_lines(selection: Selection, *, limit: int = 0) -> None:
    """Print one line per torrent for a picker: its hash first, its name last.

    `print_line` keeps a name from breaking its line or driving the
    terminal; the two Unicode line separators are not control characters,
    so they are removed here.
    """
    matched = selection.matched
    for snapshot in matched[:limit] if limit > 0 else matched:
        line = "  ".join(
            (
                snapshot.hash,
                snapshot.state,
                _format_percentage(snapshot.progress),
                _format_optional_bytes(snapshot.size),
                shown_name(snapshot.name),
            )
        )
        print_line(line.replace("\u2028", " ").replace("\u2029", " "))


def print_torrent_selection(
    selection: Selection,
    output_format: OutputFormat,
    *,
    tracker_counts: Mapping[str, int] | None = None,
    limit: int = 0,
    freed: FreedEstimate | None = None,
    sorted_by: TorrentSortField | None = None,
    instances: list[dict[str, Any]] | None = None,
) -> None:
    """Print a torrent selection, one shared shape for every filter.

    `instances` says the selection is read from several: its hashes and the
    keys of `tracker_counts` and `freed` are then `at_instance` ones, and
    every row says its instance.

    JSON/JSONL always include a normalized `filters` representation
    (`qbit_core.shared.selection.torrent_filter_to_dict`) alongside the
    usual `summary`/`torrents`. `tracker_counts=None` means no tracker
    inspection ran: every `tracker_count` renders as `null` and the
    `Trackers` column is omitted entirely.

    `limit` truncates the rendered rows, `0` meaning no limit -- the
    same vocabulary `torrents search` uses. `summary.matched` keeps
    counting every match, so the answer to "how many are there" never
    depends on how many were printed.

    `freed` adds the table column `Frees`, and under the table why a shown
    value is unknown.

    The table always has a column for the field the selection is sorted by.
    `Seeds` and `Wasted` show too in a wide terminal, or when the selection
    is filtered on them. Machine formats always carry both.
    """
    inspected = tracker_counts is not None
    matched = selection.matched
    shown = matched[:limit] if limit > 0 else matched
    torrents = [
        torrent_snapshot_to_dict(
            snapshot,
            tracker_count=(
                tracker_counts.get(snapshot.hash, 0)
                if tracker_counts is not None
                else None
            ),
        )
        for snapshot in shown
    ]
    filters = selection.request.filters
    payload = {
        "filters": torrent_filter_to_dict(filters),
        "summary": {
            "scanned": selection.scanned,
            "matched": len(matched),
            "returned": len(torrents),
            "truncated": len(torrents) < len(matched),
        },
        "torrents": torrents,
    }
    freed_keys = [torrent["hash"].lower() for torrent in torrents]
    if instances is not None:
        _with_instances(torrents)
        payload["instances"] = instances

    if output_format == OutputFormat.json:
        print_json_output(payload)
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(payload)
        return

    if output_format == OutputFormat.csv:
        _print_listed_csv(
            [*TORRENT_CSV_FIELDNAMES, "swarm_seeds", "wasted"],
            [
                (
                    *_torrent_csv_row(torrent),
                    _optional_cell(torrent["swarm_seeds"]),
                    _optional_cell(torrent["wasted"]),
                )
                for torrent in torrents
            ],
            torrents,
            several=instances is not None,
        )
        return

    if not filters.is_empty:
        print_line(f"Filter: {describe_shown_filter(filters)}")

    if not torrents:
        typer.echo("No torrents found.")
    else:
        columns = ["Name", "Hash", "Category", "State", "Progress", "Ratio"]
        if inspected:
            columns.append("Trackers")
        rows = [
            _torrent_audit_row(torrent, include_tracker_count=inspected)
            for torrent in torrents
        ]
        _add_metric_columns(
            columns,
            rows,
            torrents,
            seeds=(
                sorted_by is TorrentSortField.SEEDS
                or not filters.swarm_seeds.is_unset
            ),
            wasted=(
                sorted_by is TorrentSortField.WASTED
                or not filters.wasted.is_unset
            ),
        )
        if sorted_by in _SORTED_COLUMNS:
            column, cell = _SORTED_COLUMNS[sorted_by]
            columns.append(column)
            for row, snapshot in zip(rows, shown, strict=True):
                row.append(cell(snapshot))
        if freed is not None:
            _add_freed_column(columns, rows, freed, freed_keys)
        if instances is not None:
            columns.insert(0, "Instance")
            for row, torrent in zip(rows, torrents, strict=True):
                row.insert(0, torrent["instance"])

        print_table("Torrents", columns, rows)
        if freed is not None:
            _print_unknown_freed(freed, freed_keys)

    summary = {"scanned": selection.scanned, "matched": len(matched)}
    if len(torrents) < len(matched):
        # Without this the table looks complete: an operator who caps the
        # output would read the rows and never learn what he did not see.
        summary["returned"] = len(torrents)
    print_summary(summary)


_UNKNOWN_FREED_LABELS = {
    UnknownFreed.NO_PATH: (
        "a torrent has no reliable path (being moved, or without a path or "
        "a state)"
    ),
    UnknownFreed.FILE_LIST: (
        "a file list could not be read or relied on (at most "
        f"{MAX_FILE_LIST_READS} are read)"
    ),
    UnknownFreed.SIZE_ON_DISK: (
        "no reliable size on disk (files missing, or a check running)"
    ),
    UnknownFreed.LISTING: "qBittorrent lists a missing or repeated hash",
}


def _print_unknown_freed(freed: FreedEstimate, shown: Sequence[str]) -> None:
    found = {freed.unknown_because.get(key) for key in shown}
    causes = [
        label
        for cause, label in _UNKNOWN_FREED_LABELS.items()
        if cause in found
    ]
    if causes:
        print_line(f"Frees unknown: {'; '.join(causes)}.")


UNKNOWN_METRIC_LABEL = "unknown"
UNAVAILABLE_METRIC_LABEL = "unavailable"


def _format_optional_bytes(byte_count: int | None) -> str:
    return (
        UNKNOWN_METRIC_LABEL if byte_count is None else format_bytes(byte_count)
    )


def _format_wasted(byte_count: int | None) -> str:
    """Show wasted data a server does not list as unavailable, never 0."""
    if byte_count is None:
        return UNAVAILABLE_METRIC_LABEL
    return format_bytes(byte_count)


def _format_optional_ratio(ratio: float | None) -> str:
    return UNKNOWN_METRIC_LABEL if ratio is None else f"{ratio:.2f}"


def _format_optional_date(moment: datetime | None) -> str:
    """Render one aggregate date as a labelled UTC calendar day.

    Day precision on purpose: `oldest_added_at` answers "how far back
    does this library go", a question no hour of the day refines. The
    `UTC` label is not decoration -- east of UTC+12 the bare day is off
    by one, and nothing else on the line would say so.
    """
    return (
        UNKNOWN_METRIC_LABEL
        if moment is None
        else moment.strftime("%Y-%m-%d UTC")
    )


def _format_seeding_time(library: LibraryStats) -> str:
    """Render the seeded total and its median on one line.

    The median uses `format_duration` (parser-compatible units, since
    it's retyped into `--seeded-for`); the total uses
    `format_cumulative_duration` (nobody retypes it).
    """
    median_seconds = library.seeding_time_median_seconds
    median_label = (
        UNKNOWN_METRIC_LABEL
        if median_seconds is None
        else format_duration(median_seconds)
    )
    total_label = format_cumulative_duration(library.seeding_time_total_seconds)
    return f"total {total_label} · median {median_label}"


def _format_wasted_total(library: LibraryStats) -> str:
    """Say a total missing some values is only a lower bound."""
    total = _format_wasted(library.wasted_bytes)
    if library.wasted_bytes is None or not library.wasted_unknown_torrents:
        return total
    return f"≥ {total} ({library.wasted_unknown_torrents} without a value)"


def build_torrent_stats_renderable(
    report: TorrentStatsReport,
) -> RenderableType:
    """Build the `torrents stats` view as a single Rich renderable.

    The two ratios are always labelled apart -- `Selection ratio`
    describes the torrents present and retained, `Instance ratio` the
    whole instance since always, deleted torrents included. Rendering
    both as "Ratio" would rebuild exactly the confusion the two-block
    split exists to remove.
    """
    library = report.library
    groups: list[RenderableType] = [
        _build_summary_table(
            {
                "Torrents": library.torrents,
                "Scanned": library.scanned,
                "Total size": format_bytes(library.total_size_bytes),
                "Average size": _format_optional_bytes(
                    library.average_size_bytes
                ),
                "Largest": _format_optional_bytes(library.largest_size_bytes),
            },
            title="Library",
        ),
        _build_summary_table(
            {
                "Downloaded": format_bytes(library.downloaded_bytes),
                "Uploaded": format_bytes(library.uploaded_bytes),
                "Wasted": _format_wasted_total(library),
                "Selection ratio": _format_optional_ratio(
                    library.aggregate_ratio
                ),
            },
            title="Transfer",
        ),
        _build_summary_table(
            {
                "Seeding time": _format_seeding_time(library),
                "Oldest added": _format_optional_date(library.oldest_added_at),
                "Newest added": _format_optional_date(library.newest_added_at),
            },
            title="Time",
        ),
    ]

    if report.instance is not None:
        groups.append(
            _build_summary_table(
                {
                    "Downloaded": format_bytes(
                        report.instance.all_time_downloaded_bytes
                    ),
                    "Uploaded": format_bytes(
                        report.instance.all_time_uploaded_bytes
                    ),
                    "Instance ratio": _format_optional_ratio(
                        report.instance.all_time_ratio
                    ),
                },
                title="Instance (all time)",
            )
        )

    parts: list[RenderableType] = []
    for index, group in enumerate(groups):
        if index > 0:
            parts.append("")
        parts.append(group)

    return Group(*parts)


#: Facts a history report prints on screen, the latest ones.
_SHOWN_HISTORY_EVENTS = 20


def render_history_report(
    report: HistoryReport,
    output_format: OutputFormat,
) -> None:
    """Render a `report` answer in the requested format."""
    if output_format == OutputFormat.json:
        print_json_output(history_report_to_dict(report))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(history_report_to_dict(report))
        return

    if output_format == OutputFormat.csv:
        print_csv_rows(*history_report_to_csv(report))
        _warn_history_csv(report)
        return

    print_line(
        f"Recorded days: {report.days_known} of {len(report.days)} "
        f"({report.since} to {report.until})"
    )
    print_line(f"Sent: {_history_bytes(report.sent)}")
    print_line(f"Received: {_history_bytes(report.received)}")
    if report.away_sent or report.away_received:
        print_line(
            "Of which while nothing was recorded: "
            f"{format_bytes(report.away_sent)} sent, "
            f"{format_bytes(report.away_received)} received"
        )
    if report.by is None:
        print_table(
            "Calendar",
            ["Day", "Sent", "Received"],
            [
                [
                    day.day.isoformat(),
                    _history_bytes(day.sent, day.partial),
                    _history_bytes(day.received, day.partial),
                ]
                for day in report.days
            ],
        )
    else:
        _print_history_rows(report, report.by)
    _print_history_events(report.events)


def _history_bytes(byte_count: int | None, partial: bool = False) -> str:
    if byte_count is None:
        return "unknown"
    amount = format_bytes(byte_count)
    return f"at least {amount}" if partial else amount


def _warn_history_csv(report: HistoryReport) -> None:
    """Say on stderr what the one table of a CSV leaves out of the total."""
    if report.by is None:
        sent, received = report.away_sent, report.away_received
        left_out = "Not in any day, moved while nothing was recorded"
    else:
        sent, received = report.unlisted_sent, report.unlisted_received
        left_out = f"Not in any row, {_unlisted_cause(report)}"
    if sent or received:
        print_warning(
            f"{left_out}: {format_bytes(sent)} sent, "
            f"{format_bytes(received)} received."
        )


def _unlisted_cause(report: HistoryReport) -> str:
    """Why an amount of the total is in no row."""
    if report.selected:
        return (
            "the torrent has since moved out of the selection, or its "
            "detail is not kept"
        )
    return "detail no longer kept"


def _print_history_rows(report: HistoryReport, by: HistoryGrouping) -> None:
    if report.unlisted_sent or report.unlisted_received:
        print_line(
            f"Not broken down by {by.value} ({_unlisted_cause(report)}): "
            f"{format_bytes(report.unlisted_sent)} sent, "
            f"{format_bytes(report.unlisted_received)} received"
        )
    if not report.rows:
        return
    torrent = by is HistoryGrouping.torrent
    print_table(
        f"By {by.value}",
        [
            *(["Name", "Hash"] if torrent else [by.value.title()]),
            "Sent",
            "Received",
        ],
        [
            [
                *([row.name, row.key] if torrent else [row.name or "(none)"]),
                format_bytes(row.sent),
                format_bytes(row.received),
            ]
            for row in report.rows
        ],
    )


def _describe_history_event(event: HistoryEvent) -> str:
    lasted = (
        ""
        if event.seconds is None
        else f" after {format_duration(event.seconds)}"
    )
    if not event.observed:
        lasted += " (not watched all along)"
    name, host = shown_name(event.subject), without_keys(event.subject)
    texts = {
        "arrived": f"{name} arrived",
        "removed": f"{name} removed",
        "unregistered": f"{name} is no longer registered",
        "tracker_silent": (
            f"{host} stopped answering ({event.torrents} torrents)"
        ),
        "tracker_back": f"{host} answers again{lasted}",
        "instance_silent": "qBittorrent stopped answering",
        "instance_back": f"qBittorrent answers again{lasted}",
    }
    return texts.get(event.kind, f"{event.kind} {event.subject}")


def _print_history_events(events: Sequence[HistoryEvent]) -> None:
    if not events:
        return
    shown = events[-_SHOWN_HISTORY_EVENTS:]
    title = "Facts"
    if len(shown) < len(events):
        title += f" (latest {len(shown)} of {len(events)}, all in JSON)"
    print_table(
        title,
        ["When", "What"],
        [
            [
                f"{datetime.fromtimestamp(event.at):%Y-%m-%d %H:%M}",
                _describe_history_event(event),
            ]
            for event in shown
        ],
        fold_columns={"What"},
    )


def render_torrent_stats(
    report: TorrentStatsReport,
    output_format: OutputFormat,
) -> None:
    """Render a `torrents stats` report; what a bound left out goes to
    stderr."""
    print_left_out_for_want_of_a_value(report.unknown_figures)
    if output_format == OutputFormat.json:
        print_json_output(stats_report_to_dict(report))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(stats_report_to_dict(report))
        return

    if output_format == OutputFormat.csv:
        print_csv_rows(
            ["section", "key", "value"], stats_report_to_csv_rows(report)
        )
        return

    filters = report.request.filters
    if not filters.is_empty:
        print_line(f"Filter: {describe_shown_filter(filters)}")

    console.print(build_torrent_stats_renderable(report))


_PEER_SOURCE_LABELS = {
    "dht": "DHT",
    "peer_exchange": "Peer Exchange",
    "local_discovery": "Local Discovery",
    "incoming": "Incoming",
}


def render_peer_breakdown(
    breakdown: PeerBreakdown,
    output_format: OutputFormat,
) -> None:
    """Render a `peers` report; what was left out goes to stderr."""
    by_country = breakdown.by is PeerGrouping.country
    if by_country and breakdown.countries_resolved is False:
        print_warning(
            "qBittorrent does not resolve peer countries: every peer is "
            "counted as unknown."
        )
    if breakdown.torrents_gone:
        print_warning(
            f"{breakdown.torrents_gone} torrent(s) removed since the listing."
        )
    if breakdown.torrents_failed:
        print_warning(
            f"The peers of {breakdown.torrents_failed} torrent(s) could not "
            "be read."
        )
    if breakdown.torrents_unread:
        print_warning(
            f"{breakdown.torrents_unread} torrent(s) not read: only the "
            f"{MAX_PEER_LOOKUPS} fastest are."
        )
    print_left_out_for_want_of_a_value(breakdown.unknown_figures)

    if output_format == OutputFormat.json:
        print_json_output(peer_breakdown_to_dict(breakdown))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(peer_breakdown_to_dict(breakdown))
        return

    # The unknown peers keep a line of their own, last and unnamed in CSV.
    groups = [*breakdown.groups]
    if breakdown.unknown is not None:
        groups.append(breakdown.unknown)

    if output_format == OutputFormat.csv:
        print_csv_rows(
            [
                breakdown.by.value,
                "peers",
                "torrents",
                "upload_rate",
                "download_rate",
            ],
            [
                (
                    group.name,
                    str(group.peers),
                    str(group.torrents),
                    str(group.upload_rate),
                    str(group.download_rate),
                )
                for group in groups
            ],
        )
        return

    if not breakdown.torrents_exchanging:
        print_notice("No torrent is exchanging data.")
        return
    if not groups:
        print_notice("No peer connected.")
        return

    labels = _PEER_SOURCE_LABELS if breakdown.by is PeerGrouping.source else {}
    print_table(
        f"Peers by {breakdown.by.value}",
        [breakdown.by.value.title(), "Peers", "Torrents", "Up", "Down"],
        [
            (
                labels.get(group.name, group.name) or "Unknown",
                str(group.peers),
                str(group.torrents),
                format_byte_rate(group.upload_rate),
                format_byte_rate(group.download_rate),
            )
            for group in groups
        ],
    )
    print_line(
        f"{breakdown.peers} peer(s) on {breakdown.torrents_read} torrent(s)."
    )


TRACKER_INVENTORY_CSV_FIELDNAMES = [
    "tracker",
    "torrents",
    "exclusive_torrents",
    "endpoints",
    "size_bytes",
    "downloaded_bytes",
    "uploaded_bytes",
    "ratio",
    "seeding_time_seconds",
    "buffer_bytes",
]


def _format_optional_buffer(buffer_bytes: int | None) -> str:
    """`format_bytes` with the sign, which it would otherwise clamp to 0."""
    if buffer_bytes is None:
        return UNKNOWN_METRIC_LABEL
    sign = "-" if buffer_bytes < 0 else ""
    return f"{sign}{format_bytes(abs(buffer_bytes))}"


def _optional_cell(value: int | float | None) -> str:
    """A CSV cell: empty when the value is unknown."""
    return "" if value is None else str(value)


def _tracker_inventory_payload(report: TrackerStatusReport) -> dict[str, Any]:
    """Build the `trackers list` payload every machine format renders.

    Deliberately not `tracker_aggregate_to_dict`: that one is the
    `trackers status` contract, a health report. This one is an
    inventory, and carries volume instead of endpoint health counts.
    """
    return {
        "schema_version": report.schema_version,
        "summary": {
            "trackers": len(report.trackers),
            "torrents_scanned": report.scanned_torrents,
            "torrents_matched": report.matched_torrents,
            # Without this, an inventory that read nothing is
            # indistinguishable from an instance with no tracker: both
            # render zero rows. It never changes the exit code.
            "collection_errors": report.collection_errors,
            "unread_torrents": report.unread_torrents,
            "lookup_limit": report.lookup_limit,
        },
        "trackers": [
            {
                "identity": aggregate.identity,
                "torrent_count": aggregate.torrent_count,
                "exclusive_torrent_count": aggregate.exclusive_torrent_count,
                "endpoint_count": aggregate.endpoint_count,
                "total_size_bytes": aggregate.total_size_bytes,
                "downloaded_bytes": aggregate.downloaded_bytes,
                "uploaded_bytes": aggregate.uploaded_bytes,
                "aggregate_ratio": aggregate.aggregate_ratio,
                "seeding_time_total_seconds": (
                    aggregate.seeding_time_total_seconds
                ),
                "buffer_bytes": aggregate.buffer_bytes,
            }
            for aggregate in report.trackers
        ],
    }


def render_tracker_inventory(
    report: TrackerStatusReport,
    output_format: OutputFormat,
    *,
    verbose: bool = False,
) -> None:
    """Render the `trackers list` inventory in the requested format.

    Table output is fixed six/ten columns (ten with `--verbose`),
    never adapting to terminal width; machine formats always carry
    every measure.

    Never reads `report.overall_health`: tracker health does not drive
    this command's exit code.
    """
    print_partial_reading(report)
    payload = _tracker_inventory_payload(report)

    if output_format == OutputFormat.json:
        print_json_output(payload)
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(payload)
        return

    if output_format == OutputFormat.csv:
        print_csv_rows(
            TRACKER_INVENTORY_CSV_FIELDNAMES,
            [
                (
                    aggregate.identity,
                    str(aggregate.torrent_count),
                    str(aggregate.exclusive_torrent_count),
                    str(aggregate.endpoint_count),
                    str(aggregate.total_size_bytes),
                    _optional_cell(aggregate.downloaded_bytes),
                    _optional_cell(aggregate.uploaded_bytes),
                    _optional_cell(aggregate.aggregate_ratio),
                    str(aggregate.seeding_time_total_seconds),
                    _optional_cell(aggregate.buffer_bytes),
                )
                for aggregate in report.trackers
            ],
        )
        return

    if not report.filters.is_empty:
        print_line(f"Filter: {describe_shown_filter(report.filters)}")

    if not report.trackers:
        typer.echo("No trackers found.")
    elif verbose:
        print_table(
            "Trackers",
            [
                "Tracker",
                "Torrents",
                "Excl",
                "Endpoints",
                "Size",
                "Downloaded",
                "Uploaded",
                "Buffer",
                "Ratio",
                "Seed Time",
            ],
            [
                [
                    aggregate.identity,
                    str(aggregate.torrent_count),
                    str(aggregate.exclusive_torrent_count),
                    str(aggregate.endpoint_count),
                    format_bytes(aggregate.total_size_bytes),
                    _format_optional_bytes(aggregate.downloaded_bytes),
                    _format_optional_bytes(aggregate.uploaded_bytes),
                    _format_optional_buffer(aggregate.buffer_bytes),
                    _format_optional_ratio(aggregate.aggregate_ratio),
                    # A cumulative total nobody retypes, so it reads in
                    # conventional units rather than the filter's.
                    format_cumulative_duration(
                        aggregate.seeding_time_total_seconds
                    ),
                ]
                for aggregate in report.trackers
            ],
            # A cut size reads as another size: the byte cells wrap.
            fold_columns={
                "Tracker",
                "Size",
                "Downloaded",
                "Uploaded",
                "Buffer",
            },
        )
    else:
        print_table(
            "Trackers",
            ["Tracker", "Torrents", "Size", "Uploaded", "Buffer", "Ratio"],
            [
                [
                    aggregate.identity,
                    str(aggregate.torrent_count),
                    format_bytes(aggregate.total_size_bytes),
                    _format_optional_bytes(aggregate.uploaded_bytes),
                    _format_optional_buffer(aggregate.buffer_bytes),
                    _format_optional_ratio(aggregate.aggregate_ratio),
                ]
                for aggregate in report.trackers
            ],
            fold_columns={"Tracker"},
        )

    summary = dict(payload["summary"])
    del summary["lookup_limit"]
    if not summary["unread_torrents"]:
        del summary["unread_torrents"]
    print_summary(summary)


def print_partial_reading(report: TrackerStatusReport) -> None:
    """Say on stderr which torrents a tracker report does not cover: those
    past the bound, then those whose lookup failed or was never sent."""
    if unread := report.unread_torrents:
        torrents = "torrent" if unread == 1 else "torrents"
        print_warning(
            f"Partial report: the trackers of {unread} {torrents} were not "
            f"read. This server needs one request per torrent, and a report "
            f"makes {report.lookup_limit} at most."
        )
    if failed := report.collection_errors:
        torrents = "torrent" if failed == 1 else "torrents"
        why = (
            "qBittorrent stopped answering, or the login or API key was "
            "refused or failed, so no further request was sent."
            if report.reading_stopped
            else "Their lookups failed."
        )
        print_warning(
            f"Partial report: the trackers of {failed} {torrents} could not "
            f"be read. {why}"
        )


def render_tracker_status(
    report: TrackerStatusReport,
    output_format: OutputFormat,
    *,
    verbose: bool,
) -> None:
    """Render a tracker status report in the requested format."""
    # On stderr in every format: the CSV rows cannot say it.
    print_partial_reading(report)

    if output_format == OutputFormat.json:
        print_json_output(tracker_status_report_to_dict(report))
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(tracker_status_report_to_dict(report))
        return

    if output_format == OutputFormat.csv:
        print_csv_rows(
            TRACKER_STATUS_CSV_FIELDNAMES,
            tracker_status_report_to_csv_rows(report),
        )
        return

    if not report.filters.is_empty:
        print_line(f"Filter: {describe_shown_filter(report.filters)}")

    if not report.trackers:
        typer.echo("No trackers found.")
    else:
        print_table(
            "Trackers",
            [
                "Tracker",
                "Health",
                "Torrents",
                "Endpts",
                "Healthy",
                "Warn",
                "Crit",
                "Disab",
                "Unk",
                "Unreg",
            ],
            [
                [
                    aggregate.identity,
                    aggregate.health.value,
                    str(aggregate.torrent_count),
                    str(aggregate.endpoint_count),
                    str(aggregate.healthy_count),
                    str(aggregate.warning_count),
                    str(aggregate.critical_count),
                    str(aggregate.disabled_count),
                    str(aggregate.unknown_count),
                    str(aggregate.unregistered_count),
                ]
                for aggregate in report.trackers
            ],
            fold_columns={"Tracker"},
        )

        if verbose:
            messages = [
                [aggregate.identity, aggregate.representative_message or ""]
                for aggregate in report.trackers
                if aggregate.representative_message
            ]
            if messages:
                print_table(
                    "Tracker Messages", ["Tracker", "Message"], messages
                )

    print_summary(
        {
            "scanned_torrents": report.scanned_torrents,
            "matched_torrents": report.matched_torrents,
            "trackers": len(report.trackers),
            "collection_errors": report.collection_errors,
            **(
                {"unread_torrents": report.unread_torrents}
                if report.unread_torrents
                else {}
            ),
            "overall_health": report.overall_health.value,
        }
    )


def print_torrent_details(report: dict[str, Any]) -> None:
    print_summary(
        {
            "name": shown_name(report["name"]),
            "hash": report["hash"],
            "state": report["state"],
            "progress": _format_percentage(report["progress"]),
            "ratio": f"{report['ratio']:.2f}",
            "size": format_bytes(report["size"]),
            "save_path": report["save_path"],
            "category": report["category"],
            "added_on": (
                UNKNOWN_METRIC_LABEL
                if report["added_on"] is None
                else datetime.fromtimestamp(report["added_on"], UTC).strftime(
                    "%Y-%m-%d %H:%M:%S UTC"
                )
            ),
            "active_trackers": report["active_tracker_count"],
        },
        title="Torrent",
    )

    if report["trackers"]:
        print_table(
            "Trackers",
            ["Tracker", "Details"],
            [
                [tracker["tracker"], format_endpoint_summary(tracker)]
                for tracker in report["trackers"]
            ],
        )
    else:
        typer.echo("Trackers: none")

    # DHT/PeX/LSD are counted nowhere above -- they are peer-discovery
    # mechanisms, not announce endpoints -- but "DHT is off" is still
    # something an operator reads here rather than in the WebUI.
    if report["peer_discovery"]:
        print_line(
            "Peer discovery: "
            + ", ".join(
                f"{entry['mechanism']} {entry['health']}"
                for entry in report["peer_discovery"]
            )
        )


def print_filtered_torrent_inspection(
    report: dict[str, Any],
    output_format: OutputFormat,
    *,
    description: str = "",
) -> None:
    """Print `torrents inspect`'s filtered mode.

    Same per-torrent shape as the single-hash mode, wrapped in the
    `filters`/`summary`/`torrents` envelope `torrents list` already
    uses, so one payload shape covers both read commands.
    """
    if output_format == OutputFormat.json:
        print_json_output(report)
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(report)
        return

    if description:
        print_line(f"Filter: {description}")

    if not report["torrents"]:
        typer.echo("No torrents found.")
    else:
        for torrent in report["torrents"]:
            print_torrent_details(torrent)

    print_summary(report["summary"])


SEARCH_CSV_FIELDNAMES = [
    "hash",
    "name",
    "match",
    "state",
    "category",
    "size",
    "progress",
    "ratio",
]


def _search_match_to_dict(hit: SearchHit) -> dict[str, Any]:
    """Build one `torrents search` `matches[]` entry.

    Deliberately not `torrent_snapshot_to_dict`: that one also emits
    `tracker_count`/`download_rate`/`upload_rate`, none of which are
    part of this contract. `match` is
    the ladder tier name; no numeric score is ever exposed here --
    `similarity` only reaches the table, and only under `--verbose`.
    """
    torrent = hit.torrent
    return {
        "hash": torrent.hash,
        "name": torrent.name,
        "match": hit.tier,
        "state": torrent.state,
        "category": format_category_label(torrent.category),
        "size": torrent.size,
        "progress": torrent.progress,
        "ratio": torrent.ratio,
    }


def print_search_results(
    results: SearchResults,
    output_format: OutputFormat,
    *,
    mode: SearchMode,
    limit: int,
    verbose: bool,
    instances: list[dict[str, Any]] | None = None,
) -> None:
    """Print `torrents search` results -- a ranked list, never a selector.

    `instances` says the hits come from several, their hashes `at_instance`
    keys: every match then says its instance.

    `summary` (`matched`/`returned`/`truncated`) only exists in
    `json`/`jsonl` and the table's footer, never in `csv`, which carries
    only `matches[]` rows like every other `csv` in the repo. The
    per-hit similarity score is table-only, and only under `--verbose`
    -- `match` (the tier name) is the one stable public signal, in
    every format.
    """
    matches = [_search_match_to_dict(hit) for hit in results.hits]
    summary = {
        "scanned": results.scanned,
        "matched": results.matched,
        "returned": len(results.hits),
        "limit": limit,
        "truncated": results.truncated,
    }
    payload = {
        "query": results.query,
        "normalized_query": results.normalized_query,
        "mode": mode,
        "summary": summary,
        "matches": matches,
    }
    if instances is not None:
        _with_instances(matches)
        payload["instances"] = instances

    if output_format == OutputFormat.json:
        print_json_output(payload)
        return

    if output_format == OutputFormat.jsonl:
        print_jsonl_output(payload)
        return

    if output_format == OutputFormat.csv:
        _print_listed_csv(
            SEARCH_CSV_FIELDNAMES,
            [
                (
                    match["hash"],
                    match["name"],
                    match["match"],
                    match["state"],
                    match["category"],
                    str(match["size"]),
                    str(match["progress"]),
                    str(match["ratio"]),
                )
                for match in matches
            ],
            matches,
            several=instances is not None,
        )
        return

    if not matches:
        typer.echo("No matching torrents found.")
    else:
        columns = [
            "Name",
            "Hash",
            "Match",
            "State",
            "Category",
            "Progress",
            "Ratio",
        ]
        if verbose:
            columns.append("Similarity")

        rows: list[list[str]] = []
        for hit, match in zip(results.hits, matches, strict=True):
            row = [
                match["name"],
                match["hash"],
                match["match"],
                match["state"],
                match["category"],
                _format_percentage(match["progress"]),
                f"{match['ratio']:.2f}",
            ]
            if verbose:
                row.append(
                    "" if hit.similarity is None else f"{hit.similarity:.2f}"
                )
            if instances is not None:
                row.insert(0, match["instance"])
            rows.append(row)

        if instances is not None:
            columns.insert(0, "Instance")
        print_table("Matches", columns, rows)

    print_summary(summary)


def _compared_count(changed: int, unknown: int, shared: int) -> str | int:
    """A change count that never reads as 0 for what was not compared."""
    if not unknown:
        return changed
    if unknown == shared:
        return "unknown"
    return f"{changed} (unknown for {unknown})"


def print_backup_diff(report: dict[str, Any]) -> None:
    summary = report["summary"]

    if summary["identical"]:
        typer.echo("Backup diff: exports are identical.")
        return

    if summary["identical"] is None:
        rules = "; RSS rules: unknown" if summary["rss_rules_unknown"] else ""
        print_line(
            "Backup diff: no difference found, but not everything could be "
            f"compared. Torrents with unknown category: "
            f"{summary['category_unknown']}; unknown tags: "
            f"{summary['tags_unknown']}{rules} (an export does not record "
            "them)."
        )
        return

    rules_diff = report["rss_rules"]
    rule_rows: dict[str, Any] = {}
    if rules_diff is not None:
        rule_rows = {
            key: summary[key]
            for key in (
                "rss_rules_added",
                "rss_rules_removed",
                "rss_rules_changed",
            )
        }
    elif summary["rss_rules_unknown"]:
        rule_rows = {"rss_rules": "unknown"}

    shared = summary["baseline"]["torrents"] - summary["removed_torrents"]
    print_summary(
        {
            "baseline": summary["baseline"]["source"],
            "target": summary["target"]["source"],
            "added_torrents": summary["added_torrents"],
            "removed_torrents": summary["removed_torrents"],
            "changed_torrents": summary["changed_torrents"],
            "category_changes": _compared_count(
                summary["category_changes"],
                summary["category_unknown"],
                shared,
            ),
            "tag_changes": _compared_count(
                summary["tag_changes"], summary["tags_unknown"], shared
            ),
            "tracker_usage_added": summary["tracker_usage_added"],
            "tracker_usage_removed": summary["tracker_usage_removed"],
            "tracker_usage_changed": summary["tracker_usage_changed"],
            **rule_rows,
        },
        title="Backup Diff",
    )

    if rules_diff is not None and any(rules_diff.values()):
        print_table(
            "Changed RSS Rules",
            ["Change", "Name", "Settings"],
            [
                *(["added", name, ""] for name in rules_diff["added"]),
                *(["removed", name, ""] for name in rules_diff["removed"]),
                *(
                    ["changed", change["name"], ", ".join(change["fields"])]
                    for change in rules_diff["changed"]
                ),
            ],
            fold_columns={"Settings"},
        )

    if report["added_torrents"]:
        print_table(
            "Added Torrents",
            ["Name", "Hash"],
            [
                [torrent["name"], torrent["hash"]]
                for torrent in report["added_torrents"]
            ],
        )

    if report["removed_torrents"]:
        print_table(
            "Removed Torrents",
            ["Name", "Hash"],
            [
                [torrent["name"], torrent["hash"]]
                for torrent in report["removed_torrents"]
            ],
        )

    if report["changed_torrents"]:
        print_table(
            "Changed Torrents",
            ["Name", "Hash", "Trackers Added", "Trackers Removed"],
            [
                [
                    torrent["name"],
                    torrent["hash"],
                    torrent["normalized_trackers"]["added"],
                    torrent["normalized_trackers"]["removed"],
                ]
                for torrent in report["changed_torrents"]
            ],
        )

    if report["category_changes"]:
        print_table(
            "Changed Categories",
            ["Name", "Hash", "Baseline", "Target"],
            [
                [
                    change["name"],
                    change["hash"],
                    change["baseline"] or "(none)",
                    change["target"] or "(none)",
                ]
                for change in report["category_changes"]
            ],
            # A cut value could hide where the two differ.
            fold_columns={"Baseline", "Target"},
        )

    if report["tag_changes"]:
        print_table(
            "Changed Tags",
            ["Name", "Hash", "Tags Added", "Tags Removed"],
            [
                [
                    change["name"],
                    change["hash"],
                    change["added"],
                    change["removed"],
                ]
                for change in report["tag_changes"]
            ],
            fold_columns={"Tags Added", "Tags Removed"},
        )

    tracker_usage = report["tracker_usage"]
    if tracker_usage["added"]:
        print_table(
            "Tracker Usage Added",
            ["Tracker", "Torrents"],
            [
                [tracker_url, str(torrent_count)]
                for tracker_url, torrent_count in tracker_usage["added"].items()
            ],
        )

    if tracker_usage["removed"]:
        print_table(
            "Tracker Usage Removed",
            ["Tracker", "Torrents"],
            [
                [tracker_url, str(torrent_count)]
                for tracker_url, torrent_count in tracker_usage[
                    "removed"
                ].items()
            ],
        )

    if tracker_usage["changed"]:
        print_table(
            "Tracker Usage Changed",
            ["Tracker", "Baseline", "Target"],
            [
                [item["tracker"], str(item["baseline"]), str(item["target"])]
                for item in tracker_usage["changed"]
            ],
        )


def bulk_torrent_summary_rows(
    plan: BulkTorrentActionPlan,
    *,
    status: MutationStatus,
) -> dict[str, Any]:
    """Build `print_summary` rows for a bulk torrent action plan.

    `selector`/`value` describe whichever selector was actually used
    (`--hash`, `--hashes-from` as the count it resolved to, `--all`, or
    one or more combined filters, rendered by
    `describe_torrent_filter` -- never a raw tracker URL).
    """
    if plan.torrent_hash is not None:
        selector_kind, selector_value = "hash", plan.torrent_hash
    elif plan.from_list:
        selector_kind, selector_value = "hashes", f"{plan.matched} listed"
    elif plan.select_all:
        selector_kind, selector_value = "all", "*"
    else:
        selector_kind, selector_value = (
            "filter",
            describe_torrent_filter(plan.filters),
        )

    rows: dict[str, Any] = {
        "action": plan.action,
        "selector": selector_kind,
        "value": selector_value,
        "scanned": plan.scanned,
        "matched": plan.matched,
        "modified": len(plan.changes),
        "skipped": len(plan.skipped),
    }
    if plan.action == "delete":
        rows["with_data"] = plan.delete_files
    elif plan.action == "category_set":
        rows["category"] = plan.category
        rows["category_created"] = plan.category_needs_creation
    elif plan.action in ("tag_add", "tag_remove"):
        rows["tags"] = list(plan.tags)
    elif plan.action == "throttle":
        # Numeric, and `0` for unlimited: these are the values
        # qBittorrent itself reports as `dl_limit`/`up_limit`, so a
        # caller verifying its own throttle compares them directly
        # against `torrents list` rather than translating first. `None`
        # keeps "not requested" distinct from "unlimited".
        rows["download_limit"] = plan.download_limit
        rows["upload_limit"] = plan.upload_limit
    rows["status"] = status
    return rows


def bulk_torrent_result_to_dict(
    plan: BulkTorrentActionPlan,
    *,
    status: MutationStatus,
    dry_run: bool,
    applied: bool,
) -> dict[str, Any]:
    """Build the `--format json` payload for a bulk torrent action.

    Wraps `bulk_torrent_summary_rows` rather than restating it, so the
    machine payload and the Rich summary can never disagree about what a
    plan matched or changed. `hashes` is what the table only showed
    under `--verbose`, and what a caller needs to know *which* torrents
    a preview covered rather than just how many.
    """
    rows = bulk_torrent_summary_rows(plan, status=status)
    return {
        **rows,
        "status": str(rows["status"]),
        "dry_run": dry_run,
        "applied": applied,
        "hashes": [change.hash for change in plan.changes],
        **_delete_files_to_dict(plan),
        **_category_moves_to_dict(plan),
    }


def _category_moves_to_dict(plan: BulkTorrentActionPlan) -> dict[str, Any]:
    """The fields only a category action adds to the payload."""
    if plan.moves is None:
        return {}
    return {
        "move_destinations": list(plan.moves.destinations),
        "moving_hashes": list(plan.moves.moving),
        "may_move": [
            {"hash": move.hash, "reason": str(move.reason)}
            for move in plan.moves.may_move
        ],
        "switched_to_manual_hashes": list(plan.moves.switched_to_manual),
    }


def print_category_moves(plan: BulkTorrentActionPlan) -> None:
    """Say which files a category action moves; nothing when it moves none."""
    if plan.moves is None:
        return
    for line in describe_category_moves(plan.moves):
        console.print(literal(line))


def _delete_files_to_dict(plan: BulkTorrentActionPlan) -> dict[str, Any]:
    """The fields only a delete with data adds to the payload."""
    if plan.files is None:
        return {}
    return {
        "selected_bytes": plan.files.selected_bytes,
        "freed_bytes": plan.files.freed_bytes,
        "freed_bytes_is_minimum": plan.files.freed_is_minimum,
        "kept_bytes": plan.files.kept_bytes,
        "not_downloaded_bytes": plan.files.not_downloaded_bytes,
        "counted_once_bytes": plan.files.counted_once_bytes,
        **(
            {"hardlinked_bytes": plan.files.hardlinked_bytes}
            if plan.files.hardlinked_bytes
            else {}
        ),
        "delete_shared_files": plan.delete_shared_files,
        "shared_files": [
            {
                "hash": entry.hash,
                "name": entry.name,
                "reason": str(entry.reason),
                "kept": not plan.delete_shared_files,
                "used_by": [
                    {"hash": ref.hash, "name": ref.name}
                    for ref in entry.used_by
                ],
                "used_by_count": len(entry.used_by) + entry.used_by_unnamed,
            }
            for entry in plan.files.shared
        ],
    }


def bulk_delete_confirmation_message(plan: BulkTorrentActionPlan) -> str:
    shared = len(plan.files.shared) if plan.files else 0
    if not plan.delete_files:
        scope = "(downloaded data is kept on disk)"
    elif not shared and plan.delete_shared_files:
        scope = "and their downloaded data, even files other torrents use"
    elif not shared:
        scope = "and their downloaded data"
    elif plan.delete_shared_files:
        scope = (
            f"and their downloaded data, including the data of {shared} "
            "that is or may be used outside the selection"
        )
    else:
        scope = (
            f"and their downloaded data, keeping the data of {shared} "
            "that is or may be used outside the selection"
        )
    return (
        f"Permanently delete {len(plan.changes)} torrent(s) {scope}? "
        "This cannot be undone."
    )


def bulk_delete_question_start(plan: BulkTorrentActionPlan) -> str:
    """How the one question over several instances says what a delete takes."""
    if not plan.delete_files:
        taken = "(downloaded data is kept on disk)"
    elif plan.delete_shared_files:
        taken = "and their downloaded data, even files other torrents use,"
    else:
        taken = "and their downloaded data"
    return f"Permanently delete torrents {taken} on"


MAX_DISPLAYED_DELETE_NAMES = 10


def print_bulk_delete_listing(
    plan: BulkTorrentActionPlan,
    *,
    applied: bool,
    verbose: bool,
) -> None:
    """Name the torrents a delete plan removes, before and after the removal.

    The first `MAX_DISPLAYED_DELETE_NAMES` names, then a count of the
    rest; `verbose` gives the whole Details table instead.
    """
    if verbose:
        print_bulk_torrent_details(plan, applied=applied)
    else:
        _print_delete_names(plan, applied=applied)
    if plan.delete_shared_files:
        console.print(
            "With --delete-shared-files, files that other torrents use are "
            "deleted too."
        )
    _print_shared_files(plan, applied=applied, verbose=verbose)
    _print_left_out_by_links(plan)
    _print_freed_space(plan)


def _print_freed_space(plan: BulkTorrentActionPlan) -> None:
    """End a delete with data on the space it frees, next to the size
    selected. An unknown figure says so; it is never shown as 0."""
    files = plan.files
    if files is None or not plan.changes:
        return
    if files.freed_bytes is None:
        freed = "an unknown amount"
    else:
        freed = format_bytes(files.freed_bytes)
        if files.freed_is_minimum:
            freed = f"at least {freed}"
    selected = _format_optional_bytes(files.selected_bytes)
    # The figure the delete is run for stands out; unknown, it does not.
    style = "" if files.freed_bytes is None else "bold cyan"
    # With the links read, what the chosen torrents share is not held back.
    shared = files.counted_once_bytes if plan.links_counted else None
    gap = [
        f"{format_bytes(byte_count)} {reason}"
        for byte_count, reason in (
            (files.kept_bytes, "in torrents that keep their files"),
            (files.not_downloaded_bytes, "not downloaded"),
            (
                None if plan.links_counted else files.counted_once_bytes,
                "counted once in shared files",
            ),
            (files.hardlinked_bytes, "held by hardlinks"),
        )
        if byte_count
    ]
    if gap:
        console.print(literal(f"Not freed: {', '.join(gap)}."))
    if shared:
        console.print(
            literal(
                f"Shared between them: {format_bytes(shared)}, counted once."
            )
        )
    console.print(
        Text.assemble(
            "Frees ",
            literal(freed, style),
            literal(f" of {selected} selected."),
        )
    )
    if not plan.links_counted:
        console.print(
            "Hardlinks are not detected: a file linked elsewhere frees no "
            "space."
        )


def _print_left_out_by_links(plan: BulkTorrentActionPlan) -> None:
    """Name the torrents whose links changed after the preview."""
    left = plan.left_out_by_links
    if not left:
        return
    console.print(
        literal(f"Left out, now hardlinked or not readable ({len(left)}):")
    )
    for change in left[:MAX_DISPLAYED_DELETE_NAMES]:
        console.print(literal(f"  {shown_name(change.name)}"))
    if len(left) > MAX_DISPLAYED_DELETE_NAMES:
        hidden = len(left) - MAX_DISPLAYED_DELETE_NAMES
        console.print(literal(f"  and {hidden} more"))


def _print_delete_names(plan: BulkTorrentActionPlan, *, applied: bool) -> None:
    if not plan.changes:
        return

    count = len(plan.changes)
    heading = (
        f"Deleted {count} torrent(s):"
        if applied
        else f"Torrents to delete ({count}):"
    )
    console.print(literal(heading))
    for change in plan.changes[:MAX_DISPLAYED_DELETE_NAMES]:
        console.print(Text.assemble("  ", literal(shown_name(change.name))))
    hidden = count - MAX_DISPLAYED_DELETE_NAMES
    if hidden > 0:
        console.print(
            literal(f"  ... and {hidden} more (--verbose lists all).")
        )


MAX_DISPLAYED_SHARERS = 3


def _first_names(refs: Sequence[TorrentRef], count: int, limit: int) -> str:
    """Up to `limit` names of `refs`, then how many of `count` are left."""
    named = refs[:limit]
    names = ", ".join(shown_name(ref.name) for ref in named)
    hidden = count - len(named)
    return f"{names} and {hidden} more" if hidden > 0 else names


def _shared_files_line(
    entry: SharedFiles, *, verbose: bool, listed: set[str]
) -> str:
    """`listed` holds the hashes of the selected torrents reported as
    shared: one of them named as a sharer keeps its files."""
    name = shown_name(entry.name)
    if entry.reason is SharedReason.OWN_PATH_UNKNOWN:
        return f"  {name}: qBittorrent gives no reliable path for these files"
    if entry.leaves_folder:
        return f"  {name}: its file list names a path that may leave its folder"
    if not entry.used_by:
        return (
            f"  {name}: qBittorrent lists a missing or repeated hash, "
            "so these files cannot be told apart"
        )
    used = (
        "these files are also used by"
        if entry.reason is SharedReason.SHARED
        else "cannot tell these files apart from those of"
    )
    count = len(entry.used_by) + entry.used_by_unnamed
    limit = len(entry.used_by) if verbose else MAX_DISPLAYED_SHARERS
    names = _first_names(entry.used_by, count, limit)
    if entry.used_by[0].hash in listed:
        keeps = "keeps its" if count == 1 else "keep their"
        return f"  {name}: {used} {names}, which {keeps} files"
    others = f"{count} torrent(s) outside the selection"
    return f"  {name}: {used} {others}: {names}"


def _print_shared_files(
    plan: BulkTorrentActionPlan, *, applied: bool, verbose: bool
) -> None:
    """Name the selected torrents whose files others use, or may."""
    if plan.files is None or not plan.files.shared:
        return

    shared = plan.files.shared
    count = len(shared)
    if not plan.delete_shared_files:
        heading = f"Files kept on disk for {count} torrent(s):"
    elif applied:
        heading = f"Shared or unproven files deleted for {count} torrent(s):"
    else:
        heading = f"Shared or unproven files to delete for {count} torrent(s):"
    console.print(literal(heading))

    limit = None if verbose else MAX_DISPLAYED_DELETE_NAMES
    listed = {entry.hash for entry in shared}
    for entry in shared[:limit]:
        line = _shared_files_line(entry, verbose=verbose, listed=listed)
        console.print(literal(line))
    hidden = 0 if limit is None else count - limit
    if hidden > 0:
        console.print(
            literal(f"  ... and {hidden} more (--verbose lists all).")
        )
    if plan.delete_shared_files:
        return
    pathless = plan.files.pathless
    if pathless:
        names = _first_names(
            pathless,
            len(pathless),
            len(pathless) if verbose else MAX_DISPLAYED_SHARERS,
        )
        console.print(
            literal(
                f"qBittorrent gives no reliable path for {len(pathless)} "
                f"torrent(s): {names}. One being moved, or without metadata "
                "or a state, has none. Wait until it does, or remove them "
                "first if they have no files yet."
            )
        )
    if plan.files.read_limit_reached:
        console.print(
            literal(
                f"Only {MAX_FILE_LIST_READS} file lists are read: torrents "
                "past that count as using their whole folder."
            )
        )
    if not applied:
        console.print(
            "Those torrents are still removed; only their files stay. Use "
            "--delete-shared-files to delete their files anyway."
        )


def print_bulk_torrent_details(
    plan: BulkTorrentActionPlan,
    *,
    applied: bool,
) -> None:
    if not plan.changes and not plan.skipped:
        return

    change_label = plan.action if applied else f"would_{plan.action}"
    rows = [[change_label, change.name, change.hash] for change in plan.changes]
    rows += [[skip.reason, skip.name, skip.hash] for skip in plan.skipped]

    print_table("Details", ["Action", "Name", "Hash"], rows)


def addition_summary_rows(
    plan: TrackerAdditionPlan,
    *,
    status: MutationStatus,
) -> dict[str, Any]:
    return {
        "scanned": plan.scanned,
        "matched": plan.matched,
        "matched_source": plan.matched_source,
        "already_had_target": len(plan.already_had_target),
        "modified": len(plan.changes),
        "status": status,
    }


def print_addition_details(plan: TrackerAdditionPlan, *, applied: bool) -> None:
    if not plan.changes and not plan.already_had_target:
        return

    change_label = "added" if applied else "would_add"
    rows = [[change_label, c.name, c.hash] for c in plan.changes]
    rows += [
        ["already_had_target", c.name, c.hash] for c in plan.already_had_target
    ]
    print_table("Details", ["Action", "Name", "Hash"], rows)


def _shown_host(tracker: str) -> str:
    return without_keys(redact_tracker_identity(tracker))


def addition_confirmation_message(plan: TrackerAdditionPlan) -> str:
    return (
        f"Add tracker {_shown_host(plan.target_tracker)} to "
        f"{len(plan.changes)} torrent(s) already using "
        f"{_shown_host(plan.source_tracker)}?"
    )


def removal_summary_rows(
    plan: TrackerRemovalPlan,
    *,
    status: MutationStatus,
) -> dict[str, Any]:
    return {
        "scanned": plan.scanned,
        "matched": plan.matched,
        "matched_tracker": plan.matched_tracker,
        "modified": len(plan.changes),
        "removed_urls": plan.removed_url_count,
        "status": status,
    }


def print_removal_details(plan: TrackerRemovalPlan, *, applied: bool) -> None:
    if not plan.changes:
        return

    change_label = "removed" if applied else "would_remove"
    print_table(
        "Details",
        ["Action", "Name", "Hash", "URLs"],
        [
            [change_label, c.name, c.hash, str(len(c.urls))]
            for c in plan.changes
        ],
    )


def removal_confirmation_message(plan: TrackerRemovalPlan) -> str:
    return (
        f"Remove tracker {_shown_host(plan.tracker)} from "
        f"{plan.matched_tracker} torrent(s) "
        f"({plan.removed_url_count} URL(s) total)? Private torrents relying "
        "solely on this tracker will lose their announce."
    )


def replacement_summary_rows(
    plan: TrackerReplacementPlan,
    *,
    status: MutationStatus,
) -> dict[str, Any]:
    already_had_target = sum(
        1 for change in plan.changes if change.already_had_target
    )
    return {
        "scanned": plan.scanned,
        "matched": plan.matched,
        "matched_source": plan.matched_source,
        "already_had_target": already_had_target,
        "modified": len(plan.changes),
        "replaced_urls": plan.replaced_url_count,
        "removed_urls": plan.removed_url_count,
        "status": status,
    }


def print_replacement_details(
    plan: TrackerReplacementPlan,
    *,
    applied: bool,
) -> None:
    if not plan.changes:
        return

    rows: list[list[str]] = []
    for change in plan.changes:
        if change.already_had_target:
            label = "removed_source" if applied else "would_remove_source"
        else:
            label = "replaced" if applied else "would_replace"
        info = f"{len(change.remove_urls)} removed"
        if change.replace_url is not None:
            info = f"1 replaced, {info}"
        rows.append([label, change.name, change.hash, info])

    print_table("Details", ["Action", "Name", "Hash", "Info"], rows)


_KEEP_A_KEY = "To keep one, put {passkey} where it goes in --target."


def replacement_confirmation_message(plan: TrackerReplacementPlan) -> str:
    message = (
        f"Replace {_shown_host(plan.source_tracker)} with "
        f"{_shown_host(plan.target_tracker)} on "
        f"{plan.matched_source} torrent(s) "
        f"({plan.replaced_url_count} replaced, {plan.removed_url_count} "
        "removed)? Private torrents relying solely on the source tracker "
        "will lose their announce until the target tracker takes over."
    )
    if plan.key_lost_count:
        message += (
            f" {plan.key_lost_count} of them would lose their tracker key: "
            f"the address left in place has none. {_KEEP_A_KEY}"
        )
    return message


def print_replacement_key_warning(
    plan: TrackerReplacementPlan, *, applied: bool
) -> None:
    if not plan.key_lost_count:
        return

    lost = "lost" if applied else "would lose"
    advice = "" if applied else f" {_KEEP_A_KEY}"
    print_warning(
        f"{plan.key_lost_count} torrent(s) {lost} their tracker key: the "
        f"address left in place has none.{advice}"
    )


def passkey_summary_rows(
    plan: PasskeyReplacementPlan,
    *,
    status: MutationStatus,
) -> dict[str, Any]:
    """Build `print_summary` rows for a passkey replacement plan.

    Deliberately excludes every field derived from `change.stale_urls`:
    only counts ever reach this summary.
    """
    rows: dict[str, Any] = {
        "scanned": plan.scanned,
        "matched": plan.matched,
        "matched_source": plan.matched_source,
        "already_up_to_date": plan.already_up_to_date,
        "modified": len(plan.changes),
        "replaced_urls": plan.replaced_url_count,
    }
    if plan.removed_url_count:
        rows["removed_urls"] = plan.removed_url_count
    if plan.not_covered is not None:
        rows["not_covered"] = plan.not_covered
    if plan.written_otherwise:
        rows["old_key_written_otherwise"] = plan.written_otherwise
    elif (
        not plan.tracker_template
        and not plan.changes
        and plan.already_up_to_date
    ):
        rows["old_key"] = (
            f"in no URL, the new one in {plan.already_up_to_date} "
            "torrent(s): already replaced, or the two keys swapped"
        )
    rows["status"] = status
    return rows


def print_passkey_forms(plan: PasskeyReplacementPlan) -> None:
    """Print the URL forms holding the old passkey, every secret masked."""
    if not plan.forms:
        return

    print_table(
        "Tracker URL forms",
        ["Form", "Torrents"],
        [[form.form, str(form.torrent_count)] for form in plan.forms],
        fold_columns={"Form"},
    )


def print_passkey_details(
    plan: PasskeyReplacementPlan,
    *,
    applied: bool,
) -> None:
    """Print verbose passkey replacement details, if any.

    Only ever prints `change.hash` / `change.name` / `change.stale_url_count`
    -- never `change.stale_urls`, which carries the new passkey.
    """
    if not plan.changes:
        return

    change_label = "replaced" if applied else "would_replace"
    print_table(
        "Details",
        ["Action", "Name", "Hash", "URLs"],
        [
            [change_label, c.name, c.hash, str(c.stale_url_count)]
            for c in plan.changes
        ],
    )


def passkey_confirmation_message(plan: PasskeyReplacementPlan) -> str:
    """Build the confirmation prompt for `trackers replace-passkey`.

    Never includes the old or new passkey, or any tracker URL.
    """
    urls = f"{plan.replaced_url_count} tracker URL(s) total"
    if plan.removed_url_count:
        urls += f", {plan.removed_url_count} old one(s) removed"
    return (
        f"Update the passkey on {len(plan.changes)} torrent(s) "
        f"({urls})? An incorrect "
        "passkey will break every affected torrent's announce until "
        "corrected."
    )


def import_summary_rows(
    plan: TorrentImportPlan,
    *,
    status: MutationStatus,
    save_path: str | None,
    category: str | None,
    tags: Sequence[str],
    paused: bool,
) -> dict[str, Any]:
    """Build `print_summary` rows for a torrent import plan.

    Never includes `display_name` or any torrent-derived text -- only
    counts and the caller-supplied placement options.
    """
    return {
        "discovered": plan.discovered,
        "valid": len(plan.candidates),
        "existing": len(plan.existing_hashes),
        "duplicates": len(plan.duplicate_hashes),
        "invalid": len(plan.invalid_entries),
        "ready": len(plan.ready),
        "state": "paused" if paused else "started",
        "save_path": save_path or "(qBittorrent default)",
        "category": category or "(none)",
        "tags": ", ".join(tags) if tags else "(none)",
        "status": status,
    }


def import_confirmation_message(plan: TorrentImportPlan) -> str:
    return f"Import {len(plan.ready)} torrent(s)?"


def print_existing_notice(count: int) -> None:
    err_console.print(
        literal(f"{count} torrent(s) already present, skipped.", "yellow")
    )


MAX_DISPLAYED_IMPORT_FAILURES = 10


# A POST is sent again after a cut connection or a 5xx answer.
_UNCONFIRMED_ADD = (
    "A failed or refused torrent may still have reached qBittorrent: "
    "check `torrents list`."
)


def print_import_outcome(result: TorrentImportResult | None) -> None:
    """Say which torrents qBittorrent did not confirm, below the summary
    that reads `INCOMPLETE`."""
    if result is None or not (result.failed or result.pending_hashes):
        return
    total = (
        len(result.imported_hashes)
        + len(result.failed)
        + len(result.pending_hashes)
    )
    err_console.print(
        literal(
            f"Import incomplete: {len(result.imported_hashes)} of {total} "
            f"torrent(s) imported, {len(result.failed)} not imported, "
            f"{len(result.pending_hashes)} pending.",
            "bold red",
        )
    )
    for failure in result.failed[:MAX_DISPLAYED_IMPORT_FAILURES]:
        err_console.print(
            Text.assemble(
                "  ",
                literal(failure.source_name),
                ": ",
                literal(failure.message),
            )
        )
    hidden = len(result.failed) - MAX_DISPLAYED_IMPORT_FAILURES
    if hidden > 0:
        err_console.print(
            literal(f"  ... and {hidden} more (--format json lists all).")
        )
    if result.pending_hashes:
        err_console.print(
            "Pending torrents are accepted but not yet added by "
            "qBittorrent; they are not counted as imported."
        )
    if result.failed:
        err_console.print(literal(_UNCONFIRMED_ADD))


def import_result_to_dict(
    plan: TorrentImportPlan,
    result: TorrentImportResult | None,
    *,
    dry_run: bool,
    source: str,
) -> dict[str, Any]:
    """Build the `torrents import --format json` payload.

    `results` stays empty in dry-run (nothing was attempted); on a real
    import it lists one entry per attempted torrent.
    """
    results: list[dict[str, Any]] = []
    if result is not None:
        results = (
            [
                {"hash": info_hash, "status": "imported"}
                for info_hash in result.imported_hashes
            ]
            + [
                {
                    "hash": failure.info_hash,
                    "status": "failed",
                    "message": failure.message,
                }
                for failure in result.failed
            ]
            + [
                {"hash": info_hash, "status": "pending"}
                for info_hash in result.pending_hashes
            ]
        )

    return {
        "dry_run": dry_run,
        "source": source,
        "discovered": plan.discovered,
        "valid": len(plan.candidates),
        "ready": len(plan.ready),
        "existing": len(plan.existing_hashes),
        "duplicates": len(plan.duplicate_hashes),
        "invalid": len(plan.invalid_entries),
        "results": results,
    }


def torrent_add_summary_rows(
    plan: TorrentAddPlan,
    *,
    status: MutationStatus,
    category: str | None,
    tags: Sequence[str],
    stopped: bool,
) -> dict[str, Any]:
    """Build `print_summary` rows for a `torrents add` plan."""
    shown_category = "(none)"
    if category is not None:
        shown_category = (
            category
            if plan.category_exists
            else f"{category} (does not exist yet)"
        )
    save_path = "unknown"
    if plan.save_path is not None:
        save_path = f"{plan.save_path} ({plan.save_path_from})"
    return {
        "sources": len(plan.sources),
        "to add": len(plan.ready),
        "already present": len(plan.present),
        "state": "stopped" if stopped else "started",
        "save_path": save_path,
        "category": shown_category,
        "tags": ", ".join(tags) if tags else "(none)",
        "status": status,
    }


def torrent_add_confirmation_message(plan: TorrentAddPlan) -> str:
    return f"Add {len(plan.ready)} torrent(s)?"


def _torrent_add_statuses(
    plan: TorrentAddPlan, outcomes: Sequence[AddOutcome]
) -> dict[int, str]:
    return {
        **dict.fromkeys((s.position for s in plan.sources), "to add"),
        **dict.fromkeys(plan.present, "already present"),
        **{o.position: o.status for o in outcomes},
    }


def print_torrent_add_sources(
    plan: TorrentAddPlan, outcomes: Sequence[AddOutcome]
) -> None:
    """List each source by name or host, never by its link."""
    statuses = _torrent_add_statuses(plan, outcomes)
    print_table(
        "Sources",
        ["#", "Type", "Name", "Hash", "Size", "Status"],
        [
            [
                str(source.position),
                source.kind,
                source.name or source.host or "(name not shown)",
                source.info_hash or UNKNOWN_METRIC_LABEL,
                _format_optional_bytes(source.size),
                statuses[source.position],
            ]
            for source in plan.sources
        ],
        fold_columns={"Name"},
    )


def print_torrent_add_outcome(
    plan: TorrentAddPlan, outcomes: Sequence[AddOutcome]
) -> None:
    """Say what was not confirmed, and what a URL still has to deliver."""
    for outcome in outcomes:
        if outcome.status == "failed":
            err_console.print(
                literal(
                    f"argument {outcome.position}: {outcome.message}",
                    "bold red",
                )
            )
        elif outcome.status == "pending":
            err_console.print(
                literal(
                    f"argument {outcome.position}: accepted, not added yet "
                    "by qBittorrent.",
                    "yellow",
                )
            )
    if any(outcome.status == "failed" for outcome in outcomes):
        err_console.print(literal(_UNCONFIRMED_ADD))
    if any(outcome.status == "sent" for outcome in outcomes):
        err_console.print(
            "qBittorrent downloads a URL itself: check `torrents list` to "
            "see it arrive."
        )


def torrent_add_to_dict(
    plan: TorrentAddPlan,
    outcomes: Sequence[AddOutcome],
    *,
    dry_run: bool,
    category: str | None,
    tags: Sequence[str],
    stopped: bool,
) -> dict[str, Any]:
    """Build the `torrents add --format json` payload, without any link."""
    statuses = _torrent_add_statuses(plan, outcomes)
    messages = {o.position: o.message for o in outcomes if o.message}
    sources: list[dict[str, Any]] = []
    for source in plan.sources:
        entry: dict[str, Any] = {
            "position": source.position,
            "type": source.kind,
            "name": source.name,
            "host": source.host,
            "hash": source.info_hash,
            "size": source.size,
            "status": statuses[source.position].replace(" ", "_"),
        }
        if source.position in messages:
            entry["message"] = messages[source.position]
        sources.append(entry)
    return {
        "dry_run": dry_run,
        "category": category,
        "category_exists": plan.category_exists,
        "save_path": plan.save_path,
        "save_path_from": plan.save_path_from,
        "tags": list(tags),
        "stopped": stopped,
        "to_add": len(plan.ready),
        "already_present": len(plan.present),
        "sources": sources,
    }


def backup_restore_summary_rows(
    plan: BackupRestorePlan,
    *,
    status: MutationStatus,
    result: BackupRestoreResult | None = None,
) -> dict[str, Any]:
    rule_rows: dict[str, Any] = {}
    if plan.rules_status == "compared":
        # One found there since the preview was not added.
        found = 0 if result is None else len(result.rules_unchanged)
        rule_rows = {
            "rss_rules_to_add": len(plan.rule_changes) - found,
            "rss_rules_unchanged": len(plan.identical_rules) + found,
            "rss_rules_differing": len(plan.differing_rules),
        }
    elif plan.rules_status == "unknown":
        rule_rows = {"rss_rules": "unknown (not recorded in this export)"}

    return {
        "matched": plan.matched,
        "unmatched": len(plan.unmatched_hashes),
        "categories_to_create": len(plan.categories_to_create),
        "category_changes": len(plan.category_changes),
        "tag_changes": len(plan.tag_changes),
        "tracker_changes": len(plan.tracker_changes),
        **rule_rows,
        "status": status,
    }


def backup_restore_confirmation_message(plan: BackupRestorePlan) -> str:
    rules = ""
    if plan.rule_changes:
        enabled = sum(change.enabled for change in plan.rule_changes)
        rules = (
            f" and add {len(plan.rule_changes)} RSS rule(s), "
            f"{enabled} of them enabled"
        )
    return (
        f"Restore category/tags/trackers on {plan.matched} matched "
        f"torrent(s) ({len(plan.category_changes)} category, "
        f"{len(plan.tag_changes)} tag, {len(plan.tracker_changes)} "
        f"tracker change(s)){rules}?"
    )


def _added_tracker_hosts(plan: BackupRestorePlan) -> dict[str, int]:
    """How many torrents each tracker host is added to, the most first."""
    hosts = Counter(
        host
        for change in plan.tracker_changes
        for host in {
            describe_tracker_url(url).identity for url in change.added_trackers
        }
    )
    return dict(sorted(hosts.items(), key=lambda item: (-item[1], item[0])))


def print_backup_restore_notes(plan: BackupRestorePlan) -> None:
    """Say what the counts leave out, on stderr."""
    if hosts := _added_tracker_hosts(plan):
        told = ", ".join(
            f"{without_keys(host)} ({count} torrent{'' if count == 1 else 's'})"
            for host, count in hosts.items()
        )
        print_warning(f"The added trackers announce to {told}.")
    if plan.differing_rules:
        names = ", ".join(map(sanitize_tracker_text, plan.differing_rules))
        print_warning(
            "RSS rules left out, their name already taken by another rule "
            f"(other settings, or spaces apart): {names}"
        )
    if plan.rule_changes:
        print_warning(
            "RSS rules are added as recorded: the feeds, categories and "
            "folders they cite are not checked. With RSS auto-downloading "
            "on, an enabled rule may start downloading at once."
        )


def print_backup_restore_failures(result: BackupRestoreResult | None) -> None:
    """List the actions that failed, below the summary that reads
    `INCOMPLETE`."""
    if result is None or not result.failures:
        return
    err_console.print(
        literal(
            f"Restore incomplete: {len(result.failures)} action(s) failed.",
            "bold red",
        )
    )
    for failure in result.failures[:MAX_DISPLAYED_IMPORT_FAILURES]:
        name = shown_name(failure.name)
        err_console.print(
            literal(
                f"  {failure.action} {name} {failure.hash}".rstrip()
                + f": {failure.message}"
            )
        )
    hidden = len(result.failures) - MAX_DISPLAYED_IMPORT_FAILURES
    if hidden > 0:
        err_console.print(
            literal(f"  ... and {hidden} more (--format json lists all).")
        )


def print_backup_restore_details(
    plan: BackupRestorePlan,
    *,
    applied: bool,
    result: BackupRestoreResult | None = None,
) -> None:
    """Print per-torrent restore details.

    Tracker changes only ever show a count -- `added_trackers` carries
    raw announce URLs (possible passkeys), never rendered here.
    """
    if not plan.has_changes:
        return

    failures = () if result is None else result.failures
    failed = {(failure.action, failure.hash) for failure in failures}

    def label(action: str, torrent_hash: str) -> str:
        if (action, torrent_hash) in failed:
            return "failed"
        return "restored" if applied else "would_restore"

    rows: list[list[str]] = []
    for change in plan.category_changes:
        rows.append(
            [
                label("set_category", change.hash),
                "category",
                change.name,
                change.hash,
                change.category,
            ]
        )
    for change in plan.tag_changes:
        rows.append(
            [
                label("add_tags", change.hash),
                "tags",
                change.name,
                change.hash,
                ", ".join(change.added_tags),
            ]
        )
    for change in plan.tracker_changes:
        rows.append(
            [
                label("add_trackers", change.hash),
                "trackers",
                change.name,
                change.hash,
                f"{len(change.added_trackers)} url(s)",
            ]
        )
    # A rule has no hash, and its definition is never shown.
    failed_rules = {
        failure.name for failure in failures if failure.action == "set_rss_rule"
    }
    found_rules = set(() if result is None else result.rules_unchanged)
    for change in plan.rule_changes:
        name = sanitize_tracker_text(change.name)
        action = "restored" if applied else "would_restore"
        if change.name in found_rules:
            action = "unchanged"
        rows.append(
            [
                "failed" if name in failed_rules else action,
                "rss_rule",
                name,
                "",
                "enabled" if change.enabled else "disabled",
            ]
        )

    print_table("Details", ["Action", "Field", "Name", "Hash", "Detail"], rows)


def spell_out_surrogates(text: str) -> str:
    """Spell lone surrogates as `\\udXXX` text, for a CSV cell.

    No output can encode one. JSON keeps the exact value: `json.dumps`
    escapes it.
    """
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _restore_rules_to_dict(plan: BackupRestorePlan) -> dict[str, Any] | None:
    """Return `None` for an export without rules, `None` lists for one
    whose rules are unknown."""
    if plan.rules_status == "absent":
        return None

    compared = plan.rules_status == "compared"
    names = {
        "to_add": [change.name for change in plan.rule_changes],
        "unchanged": plan.identical_rules,
        "differing": plan.differing_rules,
    }
    return {
        key: list(map(sanitize_tracker_text, value)) if compared else None
        for key, value in names.items()
    }


def backup_restore_result_to_dict(
    plan: BackupRestorePlan,
    result: BackupRestoreResult | None,
    *,
    dry_run: bool,
    source: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dry_run": dry_run,
        "source": source,
        "matched": plan.matched,
        "unmatched": len(plan.unmatched_hashes),
        "categories_to_create": list(plan.categories_to_create),
        "category_changes": len(plan.category_changes),
        "tag_changes": len(plan.tag_changes),
        "tracker_changes": len(plan.tracker_changes),
        "tracker_hosts": _added_tracker_hosts(plan),
        "rss_rules": _restore_rules_to_dict(plan),
        "result": None,
    }
    if result is not None:
        payload["result"] = {
            "categories_created": list(result.categories_created),
            "categories_restored": result.categories_restored,
            "tags_restored": result.tags_restored,
            "trackers_restored": result.trackers_restored,
            "rss_rules_restored": result.rules_restored,
            "failures": [
                {
                    "hash": failure.hash,
                    "name": failure.name,
                    "action": failure.action,
                    "message": failure.message,
                }
                for failure in result.failures
            ],
        }

    return payload

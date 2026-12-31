"""Register the `explain` command group (`torrent`, `tracker`)."""

from typing import Annotated

import typer

from qbit_core.errors import ErrorCategory, InvalidInputError, require_non_blank
from qbit_core.features.explain import (
    explain_torrent,
    explain_tracker,
    explanation_exit_code,
)
from qbit_core.features.tracker_status import TrackerStatusReport
from qbit_core.features.trackers import normalize_tracker_host
from qbit_core.shared.selection import AmbiguousTorrentHashError
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.exit_codes import ExplainExitCode
from qbit_ops.cli.help_text import ShortHelpGroup, start_with, with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import REPORT_TRACKER_FILTER_HELP
from qbit_ops.cli.validation import (
    check_tracker_host,
    format_metavar,
    validate_format_support,
)
from qbit_ops.cli.wording import with_cli_commands

_TORRENT_EXAMPLE = (
    "qbit-ops explain torrent --hash 0123456789abcdef0123456789abcdef01234567"
)
_TRACKER_EXAMPLE = "qbit-ops explain tracker --tracker tracker.example"

explain_app = typer.Typer(
    help="Explain torrent or tracker state using deterministic evidence.",
    cls=ShortHelpGroup,
    epilog=start_with(_TORRENT_EXAMPLE, _TRACKER_EXAMPLE),
)


@explain_app.command(name="torrent", **with_examples(_TORRENT_EXAMPLE))
@error_boundary.catch_internal_errors
def explain_torrent_command(
    torrent_hash: Annotated[
        str,
        typer.Option(
            "--hash",
            help=(
                "Full infohash or unique leading prefix to explain "
                "(case-insensitive)."
            ),
        ),
    ],
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar("explain_torrent"),
        ),
    ] = OutputFormat.table,
) -> None:
    """Explain one torrent's current state using deterministic evidence.

    Read-only: never mutates qBittorrent, never prompts, and never
    claims a cause the collected evidence does not support. Bounded to
    the listing of that torrent, or of the library for a hash prefix, at
    most one `torrents_trackers()` call, and at most one more read: the
    queue preferences of a queued torrent, or the connection status of a
    stalled one.
    """
    validate_format_support("explain_torrent", output_format)
    try:
        torrent_hash = require_non_blank(torrent_hash, field_name="--hash")
    except InvalidInputError as error:
        error_boundary.fail(str(error), ErrorCategory.INVALID_INPUT)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    try:
        with error_boundary.qbit_error_boundary():
            client = error_boundary.create_qbit_client()
            with rendering.transient_spinner(
                "Loading torrent...", enabled=enabled
            ):
                report = explain_torrent(client, torrent_hash)
    except AmbiguousTorrentHashError as error:
        error_boundary.fail_ambiguous_hash(error)

    if report is None:
        if output_format == OutputFormat.json:
            rendering.print_json_output(
                {"explanation": None, "hash": torrent_hash}
            )
        elif output_format == OutputFormat.jsonl:
            rendering.print_jsonl_output(
                {"explanation": None, "hash": torrent_hash}
            )
        else:
            rendering.print_line(
                f"No torrent found for hash prefix: {torrent_hash}"
            )
        raise typer.Exit(code=ExplainExitCode.TARGET_UNAVAILABLE)

    rendering.render_explanation_report(
        with_cli_commands(report), output_format
    )
    raise typer.Exit(code=explanation_exit_code(report.overall_severity))


@explain_app.command(name="tracker", **with_examples(_TRACKER_EXAMPLE))
@error_boundary.catch_internal_errors
def explain_tracker_command(
    tracker: Annotated[
        str,
        typer.Option(
            "--tracker",
            help=REPORT_TRACKER_FILTER_HELP,
            callback=check_tracker_host,
        ),
    ],
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar("explain_tracker"),
        ),
    ] = OutputFormat.table,
) -> None:
    """Explain one tracker's aggregate health using deterministic evidence.

    Read-only: reuses the `trackers status` collection and its bound
    (`torrents_info()` once, at most one `torrents_trackers()` call per
    surviving torrent), restricted to the requested identity afterward
    -- no second collection pass.
    """
    validate_format_support("explain_tracker", output_format)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrent trackers...", enabled=enabled
        ) as advance:
            partial: list[TrackerStatusReport] = []
            report = explain_tracker(
                client,
                tracker,
                on_progress=advance,
                on_unread=partial.append,
            )

    # Said once the progress bar is gone, and on stderr in every format.
    for reading in partial:
        rendering.print_partial_reading(reading)

    if report is None:
        normalized = normalize_tracker_host(tracker)
        payload = {"explanation": None, "tracker": normalized}
        sentence = f"No observations found for tracker: {normalized}"
        # Torrents left out may announce to it: absent is not known.
        for reading in partial:
            payload |= {
                "unread_torrents": reading.unread_torrents,
                "collection_errors": reading.collection_errors,
            }
            missed = reading.unread_torrents + reading.collection_errors
            torrents = "torrent was" if missed == 1 else "torrents were"
            sentence += (
                f" among the torrents read; {missed} {torrents} not read."
            )
        if output_format == OutputFormat.json:
            rendering.print_json_output(payload)
        elif output_format == OutputFormat.jsonl:
            rendering.print_jsonl_output(payload)
        else:
            rendering.print_line(sentence)
        raise typer.Exit(code=ExplainExitCode.TARGET_UNAVAILABLE)

    rendering.render_explanation_report(
        with_cli_commands(report), output_format
    )
    raise typer.Exit(code=explanation_exit_code(report.overall_severity))

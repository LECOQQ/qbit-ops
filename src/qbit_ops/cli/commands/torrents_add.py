"""Register `torrents add`."""

from typing import Annotated

import typer

from qbit_core.features.torrent_import import (
    AddOutcome,
    TorrentImportError,
    apply_torrent_add,
    is_absolute_path,
    parse_add_sources,
    plan_torrent_add,
)
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.shared.execution import MutationOperation
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.commands._shared import (
    exit_if_no_targeted_matches,
    run_mutation,
)
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import DryRunOption
from qbit_ops.cli.validation import (
    format_metavar,
    validate_category_name,
    validate_format_support,
    validate_tag_names,
)
from qbit_ops.cli.wording import cli_message

# `add` renders the formats `import` does.
_FORMATS_OF = "torrents_import"


def _refuse_links(
    save_path: str | None, category: str | None, tags: list[str]
) -> None:
    """Refuse a link given to an option, unquoted: these values are printed
    back, and a link can hold a passkey."""
    values = {
        "--save-path": [save_path or ""],
        "--category": [category or ""],
        # A comma separates tags for qBittorrent.
        "--tag": [part for tag in tags for part in tag.split(",")],
    }
    for option, given in values.items():
        for value in given:
            if (
                "://" in value
                or value.strip().lower().startswith("magnet:")
                or sanitize_tracker_text(value) != value.strip()
            ):
                error_boundary.fail(
                    f"{option} must not be a link or hold a credential; "
                    "give a link as a source."
                )


@error_boundary.catch_internal_errors
def add_torrents(
    sources: Annotated[
        list[str],
        typer.Argument(
            metavar="SOURCE...",
            help="Magnet links, http(s) URLs or .torrent files.",
        ),
    ],
    dry_run: DryRunOption = True,
    assume_yes: Annotated[
        bool,
        typer.Option("--yes", help="Skip confirmation for real execution."),
    ] = False,
    save_path: Annotated[
        str | None,
        typer.Option(
            "--save-path",
            help="Absolute save path, instead of automatic management.",
        ),
    ] = None,
    category: Annotated[
        str | None,
        typer.Option("--category", help="Category of the added torrents."),
    ] = None,
    tags: Annotated[
        list[str],
        typer.Option("--tag", help="Tag to assign (repeatable)."),
    ] = [],  # noqa: B006
    stopped: Annotated[
        bool,
        typer.Option("--stopped", help="Add the torrents without starting."),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar(_FORMATS_OF),
        ),
    ] = OutputFormat.table,
) -> None:
    """Add magnet links, http(s) URLs or .torrent files.

    qBittorrent receives links as written and fetches them itself. One bad
    source adds nothing. A torrent it already has is not sent again; what
    a URL holds cannot be checked beforehand. A failed or refused torrent
    may still have reached qBittorrent: check `torrents list`.
    """
    validate_format_support(_FORMATS_OF, output_format)
    _refuse_links(save_path, category, tags)
    if category is not None:
        category = validate_category_name(category)
        # qBittorrent would drop such a name and add without a category.
        if "\\" in category or not all(category.split("/")):
            error_boundary.fail(
                "--category must not hold a backslash, start or end with a "
                "slash, or hold two slashes in a row."
            )
    validated_tags = validate_tag_names(tags) if tags else ()
    # qBittorrent would put a relative path under its default folder.
    if save_path is not None and not is_absolute_path(save_path):
        error_boundary.fail(
            "--save-path must be an absolute path on the qBittorrent server."
        )
    try:
        checked = parse_add_sources(sources)
    except TorrentImportError as error:
        error_boundary.fail(cli_message(error))

    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_spinner(
            "Reading qBittorrent...", enabled=enabled
        ):
            plan = plan_torrent_add(
                client, checked, category=category, save_path=save_path
            )

    outcomes: tuple[AddOutcome, ...] = ()

    def _apply() -> None:
        nonlocal outcomes
        outcomes = apply_torrent_add(
            client,
            plan,
            save_path=save_path,
            category=category,
            tags=validated_tags,
            stopped=stopped,
        )

    def _incomplete() -> bool:
        return any(o.status in ("failed", "pending") for o in outcomes)

    quiet = output_format == OutputFormat.json
    applied = run_mutation(
        operation=MutationOperation.TORRENTS_ADD,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=len(plan.ready),
        has_changes=bool(plan.ready),
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.torrent_add_summary_rows(
            plan,
            status=status,
            category=category,
            tags=validated_tags,
            stopped=stopped,
        ),
        confirmation_message=rendering.torrent_add_confirmation_message(plan),
        quiet=quiet,
        details=lambda _: rendering.print_torrent_add_sources(plan, outcomes),
        incomplete=_incomplete,
    )

    if quiet:
        rendering.print_json_output(
            rendering.torrent_add_to_dict(
                plan,
                outcomes,
                dry_run=not applied,
                category=category,
                tags=validated_tags,
                stopped=stopped,
            )
        )
    else:
        # `run_mutation` lists nothing when there is nothing to send, nor
        # after a partial failure behind a confirmation.
        if not plan.ready or (_incomplete() and not assume_yes):
            rendering.print_torrent_add_sources(plan, outcomes)
        rendering.print_torrent_add_outcome(plan, outcomes)

    exit_if_no_targeted_matches(len(plan.ready))

    if _incomplete():
        raise typer.Exit(code=ExitCode.ERROR)


def register(torrents_app: typer.Typer) -> None:
    torrents_app.command(
        name="add",
        **with_examples(
            "qbit-ops torrents add linux.torrent --category linux",
            "qbit-ops torrents add linux.torrent --category linux"
            " --no-dry-run",
        ),
    )(add_torrents)

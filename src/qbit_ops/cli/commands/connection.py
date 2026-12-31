"""Register the `connection` command group: check the connection, and list,
rename, remove or choose the instances."""

from collections.abc import Callable
from typing import Annotated

import typer

from qbit_core.shared.private_file import private_mode_note
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.help_text import (
    ConfigurationCommand,
    ShortHelpGroup,
    start_with,
    with_examples,
)
from qbit_ops.cli.instance_option import new_instance_name
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import DryRunOption
from qbit_ops.cli.validation import validate_format_support
from qbit_ops.config import (
    InstanceEdit,
    describe_connection_config_source,
    describe_ignored_lines,
    describe_instances,
    plan_default_instance,
    plan_instance_removal,
    plan_instance_rename,
)

connection_app = typer.Typer(
    help="Check the connection and manage the instances.",
    cls=ShortHelpGroup,
    epilog=start_with("qbit-ops connection check", "qbit-ops connection list"),
)


@connection_app.command(
    **with_examples(
        "qbit-ops connection check",
        "qbit-ops connection check --format json",
    )
)
@error_boundary.catch_internal_errors
def check(
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """Check that qBittorrent is reachable with the configured settings."""
    validate_format_support("connection_check", output_format)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    with error_boundary.qbit_error_boundary():
        with rendering.transient_spinner(
            "Checking connection...", enabled=enabled
        ):
            error_boundary.create_qbit_client()
        source = describe_connection_config_source() or "the environment"

    report = {
        "status": "ok",
        "connection": "ok",
        "message": (
            "Connection OK: qBittorrent is reachable with the settings of "
            f"{source}."
        ),
    }

    if output_format == OutputFormat.table:
        rendering.print_line(report["message"])
    elif output_format == OutputFormat.json:
        rendering.print_json_output(report)
    elif output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(report)
    else:
        rendering.print_csv_rows(
            ["key", "value"],
            [(key, str(value)) for key, value in report.items()],
        )


@connection_app.command(
    name="list",
    **with_examples(
        "qbit-ops connection list",
        "qbit-ops connection list --format json",
        cls=ConfigurationCommand,
    ),
)
@error_boundary.catch_internal_errors
def list_instances(
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """List the instances and the default one, without contacting them."""
    validate_format_support("connection_list", output_format)
    instances = describe_instances()
    ignored = describe_ignored_lines()

    if output_format == OutputFormat.table:
        rendering.print_table(
            "Instances",
            ["Name", "Default", "Host", "Credentials"],
            [
                (
                    instance.name,
                    "yes" if instance.default else "",
                    instance.host,
                    instance.credentials,
                )
                for instance in instances
            ],
            fold_columns={"Name", "Host"},
        )
        if ignored:
            rendering.print_table(
                "Ignored settings lines",
                ["Variable", "File", "Reason"],
                [
                    (line.variable, str(line.file), line.reason)
                    for line in ignored
                ],
                fold_columns={"Variable", "File", "Reason"},
            )
        return
    report = {
        "instances": [
            {
                "name": instance.name,
                "default": instance.default,
                "host": instance.host,
                "credentials": instance.credentials,
            }
            for instance in instances
        ],
        "ignored_lines": [
            {
                "variable": line.variable,
                "file": str(line.file),
                "reason": line.reason,
            }
            for line in ignored
        ],
    }
    if output_format == OutputFormat.json:
        rendering.print_json_output(report)
    elif output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(report)
    else:
        rendering.print_csv_rows(
            ["name", "default", "host", "credentials"],
            [
                (
                    instance.name,
                    str(instance.default).lower(),
                    instance.host,
                    instance.credentials,
                )
                for instance in instances
            ],
        )


@connection_app.command(
    **with_examples(
        "qbit-ops connection rename seedbox nas",
        "qbit-ops connection rename seedbox nas --no-dry-run",
        cls=ConfigurationCommand,
    )
)
@error_boundary.catch_internal_errors
def rename(
    old: Annotated[
        str,
        typer.Argument(metavar="OLD", help="The instance to rename."),
    ],
    new: Annotated[
        str,
        typer.Argument(
            metavar="NEW",
            callback=new_instance_name,
            help="Its new name.",
        ),
    ],
    dry_run: DryRunOption = True,
) -> None:
    """Rename an instance in the configuration file."""
    _preview_or_apply(lambda: plan_instance_rename(old, new), dry_run)


@connection_app.command(
    **with_examples(
        "qbit-ops connection remove seedbox",
        "qbit-ops connection remove seedbox --no-dry-run",
        cls=ConfigurationCommand,
    )
)
@error_boundary.catch_internal_errors
def remove(
    name: Annotated[
        str,
        typer.Argument(metavar="NAME", help="The instance to remove."),
    ],
    dry_run: DryRunOption = True,
) -> None:
    """Remove an instance and its settings from the configuration file.

    The default instance is removed last: choose another default first.
    """
    _preview_or_apply(lambda: plan_instance_removal(name), dry_run)


@connection_app.command(
    **with_examples(
        "qbit-ops connection default seedbox",
        "qbit-ops connection default seedbox --no-dry-run",
        cls=ConfigurationCommand,
    )
)
@error_boundary.catch_internal_errors
def default(
    name: Annotated[
        str,
        typer.Argument(
            metavar="NAME", help="The instance to read when none is named."
        ),
    ],
    dry_run: DryRunOption = True,
) -> None:
    """Choose the instance read when none is named."""
    _preview_or_apply(lambda: plan_default_instance(name), dry_run)


def _preview_or_apply(plan: Callable[[], InstanceEdit], dry_run: bool) -> None:
    edit = plan()
    if edit.text is None:
        rendering.print_notice("Nothing to change.")
        return
    if dry_run:
        rendering.print_notice(f"Would change {edit.path}:")
    else:
        edit.apply()
        rendering.print_notice(f"Changed {edit.path}{private_mode_note()}:")
    for change in edit.changes:
        rendering.print_notice(f"  {change}")
    if dry_run:
        rendering.print_notice(
            "Nothing was written. Run again with --no-dry-run to apply."
        )
    for warning in edit.warnings:
        rendering.print_warning(warning)

"""``--instance NAME``, the option every command takes, and the check of a
name an instance is about to take."""

from functools import lru_cache
from typing import Annotated, Any

import typer
from typer.main import get_command_from_info
from typer.models import CommandInfo

from qbit_core.errors import InvalidInputError
from qbit_core.features.trackers import make_control_characters_visible
from qbit_ops.config import (
    RESERVED_INSTANCE_NAME,
    ConfigError,
    UnknownInstanceError,
    check_selected_instance,
    select_instance,
    select_instances,
    validate_new_instance_name,
)

# The mark a command that reads instances together carries.
SEVERAL_INSTANCES = "reads_several_instances"


def new_instance_name(ctx: typer.Context, value: str | None) -> str | None:
    """A callback for a name an instance is about to take."""
    if value is None or ctx.resilient_parsing:
        return value
    try:
        return validate_new_instance_name(value)
    except InvalidInputError as error:
        raise typer.BadParameter(
            make_control_characters_visible(str(error))
        ) from None


def _select(ctx: typer.Context, given: list[str] | None) -> list[str] | None:
    """Have the command read the instance `given`, the default one without
    any. The option given twice names two, as a comma does. A name that
    cannot be is refused here, before anything is sent."""
    # Shell completion parses the line too: it follows the default instance.
    if ctx.resilient_parsing:
        return given
    value = ",".join(given) if given else None
    if value is not None and (value == RESERVED_INSTANCE_NAME or "," in value):
        _select_several(ctx, value)
        return given
    select_instance(value)
    try:
        check_selected_instance()
    except UnknownInstanceError as error:
        raise typer.BadParameter(
            make_control_characters_visible(str(error))
        ) from None
    except ConfigError:
        pass  # the command reports it, as it does without the option
    return given


def reads_several(command: Any) -> bool:
    """Whether `command` declared that it reads instances together."""
    return getattr(command.callback, SEVERAL_INSTANCES, False)


def _select_several(ctx: typer.Context, value: str) -> None:
    # Undeclared, a command is refused: before anything is read or sent.
    select_instance(None)
    if not reads_several(ctx.command):
        raise typer.BadParameter(
            "this command reads one instance at a time: give one name."
        )
    try:
        select_instances(value)
    except ConfigError as error:
        # Never fall back on the default instance.
        raise typer.BadParameter(
            make_control_characters_visible(str(error))
        ) from None


@lru_cache
def instance_option(several: bool = False) -> Any:
    """The option, as a parameter to add to a command. `several` says that
    the command reads instances together, and its help how to name them."""
    wording = "Use this instance instead of the default one"
    if several:
        wording += ", 'all', or names separated by commas"

    def declare(
        instance: Annotated[
            list[str] | None,
            typer.Option(
                "--instance",
                metavar="NAME",
                callback=_select,
                expose_value=False,
                help=f"{wording}.",
            ),
        ] = None,
    ) -> None:
        """Only its option is used."""

    # Built as Typer builds it, without a second application.
    return get_command_from_info(
        CommandInfo(name="declare", callback=declare),
        pretty_exceptions_short=True,
        rich_markup_mode=None,
    ).params[0]

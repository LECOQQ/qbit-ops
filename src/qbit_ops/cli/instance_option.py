"""``--instance NAME``, the option every command takes, and the check of a
name an instance is about to take."""

from functools import lru_cache
from typing import Any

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
    validate_new_instance_name,
)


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


def _select(ctx: typer.Context, value: str | None) -> str | None:
    """Have the command read the instance `value`, `None` for the default
    one. A name that cannot be is refused here, before anything is sent."""
    # Shell completion parses the line too: it follows the default instance.
    if ctx.resilient_parsing:
        return value
    if value is not None and (value == RESERVED_INSTANCE_NAME or "," in value):
        raise typer.BadParameter(
            "this command reads one instance at a time: give one name."
        )
    select_instance(value)
    try:
        check_selected_instance()
    except UnknownInstanceError as error:
        raise typer.BadParameter(
            make_control_characters_visible(str(error))
        ) from None
    except ConfigError:
        pass  # the command reports it, as it does without the option
    return value


@lru_cache
def instance_option() -> Any:
    """The option, as a parameter to add to a command."""

    def declare(
        instance: str = typer.Option(
            None,
            "--instance",
            metavar="NAME",
            callback=_select,
            expose_value=False,
            help="Use this instance instead of the default one.",
        ),
    ) -> None:
        """Only its option is used."""

    # Built as Typer builds it, without a second application.
    return get_command_from_info(
        CommandInfo(name="declare", callback=declare),
        pretty_exceptions_short=True,
        rich_markup_mode=None,
    ).params[0]

"""What a usage error may quote of the command line."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import typer
from typer.core import TyperCommand, TyperGroup

from qbit_core.features.trackers import sanitize_tracker_text

# Typer raises its own copy of Click's errors.
UsageError = cast(Any, typer.BadParameter.__bases__[0])

_MAGNET = re.compile(r"(?i)magnet:\S+")
# A URL read as a path: its double slash is folded into one.
_URL_AS_PATH = re.compile(r"(?i)[a-z][a-z0-9+.-]+:/")


def _hide_addresses(text: str) -> str:
    return sanitize_tracker_text(_MAGNET.sub("<redacted-magnet>", text))


def names_an_address(path: str) -> bool:
    """Say whether a value given as a path is a URL or a magnet link."""
    return bool(_URL_AS_PATH.match(path)) or _hide_addresses(path) != path


@contextmanager
def _without_addresses() -> Iterator[None]:
    """A URL or a magnet link holds keys: no usage error repeats one."""
    try:
        yield
    except UsageError as error:
        error.message = _hide_addresses(error.message)
        raise


class RootGroup(TyperGroup):
    """The root command: every usage error of the application crosses it."""

    def make_context(self, *args: Any, **kwargs: Any) -> Any:
        with _without_addresses():
            return super().make_context(*args, **kwargs)

    def invoke(self, ctx: Any) -> Any:
        with _without_addresses():
            return super().invoke(ctx)


class SecretReadingCommand(TyperCommand):
    """A command that reads a secret, on stdin or at a prompt.

    An argument in excess may well be that secret, typed in the wrong
    place: it is refused without being repeated.
    """

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        ctx.allow_extra_args = True
        rest = super().parse_args(ctx, args)
        if ctx.args and not ctx.resilient_parsing:
            raise typer.BadParameter(
                "This command takes no argument: a secret is never read from "
                "the command line, only from standard input or a hidden prompt."
            )
        return rest

"""What a usage error may quote of the command line."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import typer

from qbit_core.features.trackers import sanitize_tracker_text
from qbit_ops.cli.help_text import ExamplesCommand, ShortHelpGroup

# Typer raises its own copy of Click's errors.
UsageError = cast(Any, typer.BadParameter.__bases__[0])

# A typed magnet link may hold spaces, so nothing tells where it ends: it
# goes to the end of the message. The forms our own messages show are kept,
# where the message ends after them or goes on with ";". A host named
# "magnet" is followed by its port, in digits.
_MAGNET = re.compile(
    r"(?is)magnet:(?=[^\s\d])"
    r"(?!\?(?: in lower case|xt=\.\.\.\)|\))(?=;|\.?\Z))"
    r".*"
)
# A URL read as a path: its double slash is folded into one.
_URL_AS_PATH = re.compile(r"(?i)[a-z][a-z0-9+.-]+:/")


def hide_magnets(text: str) -> str:
    """Cut a magnet link, and all that follows it, out of an error message,
    the quote or parenthesis that closes the message apart."""

    def _hidden(found: re.Match[str]) -> str:
        link = found[0].removesuffix(".").rstrip("'\")")
        return "<redacted-magnet>" + found[0][len(link) :]

    return _MAGNET.sub(_hidden, text)


def _hide_addresses(text: str) -> str:
    return sanitize_tracker_text(hide_magnets(text))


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


class RootGroup(ShortHelpGroup):
    """The root command: every usage error of the application crosses it."""

    def make_context(self, *args: Any, **kwargs: Any) -> Any:
        with _without_addresses():
            return super().make_context(*args, **kwargs)

    def invoke(self, ctx: Any) -> Any:
        with _without_addresses():
            return super().invoke(ctx)


class SecretReadingCommand(ExamplesCommand):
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

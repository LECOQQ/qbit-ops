"""CLI-level exception-to-exit-code mapping and the qBittorrent client/config
construction seam every command shares.

`create_qbit_client`/`load_qbit_config` are re-exported here as the single
seam every `cli/commands/*.py` module uses: call them as
`error_boundary.create_qbit_client()`, never via a local `from ... import`
copy, so a single `monkeypatch.setattr` affects every command uniformly.
"""

import functools
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from typing import Any, NoReturn

import typer

from qbit_core.errors import (
    AppError,
    ErrorCategory,
    QbitAuthenticationError,
    QbitConnectionError,
)
from qbit_core.features.link_filter import NoFileFoundError
from qbit_core.qbit.client import is_qbit_error
from qbit_core.shared.selection import AmbiguousTorrentHashError
from qbit_ops.app_services import create_qbit_client
from qbit_ops.cli.exit_codes import ExitCode, StatusExitCode
from qbit_ops.cli.rendering import (
    print_ambiguous_hash_error,
    print_error,
    print_under_error,
    print_warning,
)
from qbit_ops.cli.wording import cli_message, in_instance_terms
from qbit_ops.config import (
    ConfigError,
    describe_config_error,
    load_qbit_config,
    path_map_variable,
    take_ignored_connection_warning,
)

__all__ = [
    "create_qbit_client",
    "load_qbit_config",
    "catch_internal_errors",
    "say_after_internal_error",
    "qbit_error_boundary",
    "fail",
    "fail_configuration",
    "fail_no_file_found",
    "NO_FILE_FOUND",
    "fail_status_usage",
    "fail_ambiguous_hash",
    "record_app_error",
    "last_app_error",
]


_SAID_AFTER = "said_after"


def say_after_internal_error(error: Exception, line: str) -> None:
    """Have `line` printed under the message, should `error` be reported as
    internal."""
    vars(error)[_SAID_AFTER] = line


def catch_internal_errors(
    command: Callable[..., None],
) -> Callable[..., None]:
    """Report an unexpected exception as an internal error, not a remote one.

    `typer.Exit` and `KeyboardInterrupt` always pass through untouched;
    anything else is a genuine programming defect and is reported with a
    concise message (no `repr()`, no traceback, no secret-bearing values)
    and the shared `ExitCode.INTERNAL` (70), regardless of the wrapped
    command's own exit-code scheme.

    `EOFError` is the exception to that: it is what a prompt raises when
    the reader closes the stream, which is a person pressing Ctrl-D to
    walk away. Reporting it as an internal error told them the tool was
    broken when they had simply changed their mind.
    """

    @functools.wraps(command)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        try:
            command(*args, **kwargs)
            # A short output is still buffered: a reader already gone is
            # met here, not by the interpreter as it shuts down.
            with suppress(AttributeError):  # `>&-` leaves no stream.
                sys.stdout.flush()
        except typer.Exit:
            raise
        except KeyboardInterrupt:
            raise
        except BrokenPipeError:
            # `| head`: Click ends the command without a word.
            raise
        except ConfigError as error:
            # From a command that reads the files outside the boundary.
            fail_configuration(error)
        except EOFError as error:
            record_app_error(
                AppError(
                    category=ErrorCategory.INVALID_INPUT,
                    code="input_abandoned",
                    message="Aborted.",
                )
            )
            raise typer.Exit(code=ExitCode.ERROR) from error
        except Exception as error:
            # A refusal that no command catches still names the CLI's flags.
            message = (
                f"Internal error: {type(error).__name__}: {cli_message(error)}"
            )
            record_app_error(
                AppError(
                    category=ErrorCategory.INTERNAL,
                    code="internal_error",
                    message=message,
                )
            )
            if line := vars(error).get(_SAID_AFTER):
                print_under_error(line)
            raise typer.Exit(code=ExitCode.INTERNAL) from error
        finally:
            _warn_about_ignored_connection_variables()

    return wrapper


def _warn_about_ignored_connection_variables() -> None:
    """Say, once, that the working directory's `.env` was not read.

    Here and not in `config`, which prints nothing; and not in the
    completion callbacks, which share that module but must stay silent.
    Only names are shown, never a value.
    """
    warning = take_ignored_connection_warning()
    if warning:
        print_warning(warning)


last_app_error: AppError | None = None
"""The most recently constructed `AppError`, for tests to assert on
structured fields instead of parsing rendered stderr text."""

# The instance whose errors are said, when a command reads several.
_about = ""


@contextmanager
def about_instance(name: str) -> Iterator[None]:
    """Name `name` in every error rendered until the block ends."""
    global _about
    previous, _about = _about, name
    try:
        yield
    finally:
        _about = previous


def about(message: str) -> str:
    """`message` naming the instance read, when a command reads several."""
    return f"{_about}: {message}" if _about else message


def record_app_error(
    app_error: AppError, *, render: bool = True, keep_layout: bool = False
) -> None:
    """Record `app_error` as the last handled failure.

    Prints `app_error.message` to stderr via `print_error()` unless
    `render` is `False` (used by `fail_ambiguous_hash()`, which renders
    the candidate list itself instead of a plain message line).
    """
    global last_app_error
    last_app_error = app_error
    if render:
        print_error(about(app_error.message), keep_layout=keep_layout)


def fail(
    message: str,
    category: ErrorCategory = ErrorCategory.DOMAIN_FAILURE,
    *,
    code: str | None = None,
    target: str | None = None,
    keep_layout: bool = False,
    exit_code: ExitCode = ExitCode.ERROR,
) -> NoReturn:
    """Build an `AppError`, print its message, and exit with `exit_code`.

    `code` defaults to `category.value` when omitted. `target` is a
    safe identity (a hash prefix, a normalized tracker host) -- never a
    raw tracker URL or credential. `keep_layout=True` is only for a
    message qbit-ops composes itself on several lines, with any
    third-party part already neutralized: by default line breaks and tabs
    are made visible.
    """
    record_app_error(
        AppError(
            category=category,
            code=code or category.value,
            message=message,
            target=target,
        ),
        keep_layout=keep_layout,
    )
    raise typer.Exit(code=exit_code)


def fail_configuration(error: ConfigError) -> NoReturn:
    """Report a configuration error: one text and one code, whoever asks."""
    fail(
        describe_config_error(error),
        ErrorCategory.CONFIGURATION,
        exit_code=ExitCode.INVALID_USAGE,
    )


#: The code of an instance whose files are not found here: one instance's
#: paths, so the others are still read.
NO_FILE_FOUND = "no_file_found"


def fail_no_file_found(error: NoFileFoundError, after: str = "") -> NoReturn:
    """Report that no file of the library is on this machine, as a
    configuration error. The message shows no path."""
    said = ConfigError(
        f"{error} Set {path_map_variable()} to say where its folders are "
        f"here.{after}"
    )
    fail(
        describe_config_error(said),
        ErrorCategory.CONFIGURATION,
        code=NO_FILE_FOUND,
        exit_code=ExitCode.INVALID_USAGE,
    )


def fail_status_usage(
    message: str,
    category: ErrorCategory = ErrorCategory.INVALID_INPUT,
) -> NoReturn:
    """Build an `AppError` and exit with `status`'s invalid-usage code.

    `category` defaults to `INVALID_INPUT` (a rejected option
    combination); pass `CONFIGURATION` for a `ConfigError`-driven failure.
    """
    record_app_error(
        AppError(category=category, code=category.value, message=message)
    )
    raise typer.Exit(code=StatusExitCode.INVALID_USAGE)


def fail_ambiguous_hash(error: AmbiguousTorrentHashError) -> NoReturn:
    """Print ambiguous hash candidates and exit with a failure code.

    Deliberately reuses `ExitCode.ERROR` rather than introducing a new
    ambiguity-specific exit code.
    """
    record_app_error(
        AppError(
            category=ErrorCategory.AMBIGUOUS,
            code="ambiguous_hash",
            message=f"Hash prefix '{error.value}' matches multiple torrents.",
            remediation="Use a longer prefix.",
            target=error.value,
        ),
        render=False,
    )
    if _about:
        print_error(about("this hash prefix is ambiguous."))
    print_ambiguous_hash_error(error.value, error.candidates)
    raise typer.Exit(code=ExitCode.ERROR)


@contextmanager
def qbit_error_boundary() -> Iterator[None]:
    """Convert expected qBittorrent/config failures into a rendered CLI error.

    Reports known failure modes (invalid configuration, authentication
    rejection, connection/API unavailability) through `fail()`. Anything
    else is left to propagate to `catch_internal_errors` as a genuine
    programming bug. `except Exception` is narrowed by `is_qbit_error()`,
    not widened by it. Keep the `with` block scoped to exactly the
    client-creation-plus-domain-call span: `typer.Exit` is a
    `RuntimeError` subclass, so widening it risks swallowing an `Exit`
    raised by rendering code further down the same command.
    """
    try:
        yield
    except typer.Exit:
        raise
    except ConfigError as error:
        fail_configuration(error)
    except NoFileFoundError as error:
        fail_no_file_found(error)
    except QbitAuthenticationError as error:
        fail(in_instance_terms(str(error)), ErrorCategory.AUTHENTICATION)
    except QbitConnectionError as error:
        fail(in_instance_terms(str(error)), ErrorCategory.UNAVAILABLE)
    except OSError as error:
        fail(
            f"qBittorrent API error: {cli_message(error)}",
            ErrorCategory.UNAVAILABLE,
        )
    except Exception as error:
        if not is_qbit_error(error):
            raise
        fail(
            f"qBittorrent API error: {cli_message(error)}",
            ErrorCategory.UNAVAILABLE,
        )

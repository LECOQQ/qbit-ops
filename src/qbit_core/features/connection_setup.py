"""Guided qBittorrent connection setup, shared by the CLI and the TUI.

Owns the whole contract behind `qbit-ops init` and the TUI's first-run
form: validating the values, testing them, writing them privately, and
naming whatever already takes precedence over the file just written.
Prompting and rendering stay in the two façades.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from qbit_core.config import (
    ANY_CREDENTIALS,
    API_KEY_VARIABLE,
    CONNECTION_VARIABLES,
    HOST_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
    validate_api_key,
)
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitConnectionError,
    QbitCoreError,
    require_non_blank,
)
from qbit_core.qbit.client import create_qbit_client, failure_text
from qbit_core.shared.private_file import write_private_text

__all__ = [
    "ConnectionAttempt",
    "DEFAULT_HOST",
    "DEFAULT_USERNAME",
    "ENV_FILE_MODE",
    "EnvFileExistsError",
    "MaskingKind",
    "MaskingSource",
    "build_connection_config",
    "detect_masking_sources",
    "read_env_file_to_replace",
    "render_env_file",
    "render_env_line",
    "try_connection",
    "write_connection_env_file",
]

DEFAULT_HOST = "http://localhost:8080"
DEFAULT_USERNAME = "admin"

ENV_FILE_MODE = 0o600
ENV_DIRECTORY_MODE = 0o700

# A line break would end the assignment outright.
_UNREPRESENTABLE_SUBSTRINGS: tuple[tuple[str, str], ...] = (
    ("\n", "a line break"),
    ("\r", "a line break"),
    # No environment variable holds one.
    ("\0", "a NUL byte"),
)

# The env-file loader expands `${NAME}` whatever the quotes. No variable has
# an empty name, so `${:-$}` always reads back as its default, a `$`.
_LITERAL_DOLLAR_BRACE = "${:-$}{"


class EnvFileExistsError(QbitCoreError):
    """Report that the target env file is already present.

    Carries `path` so a façade can name the file it refused to
    overwrite without re-deriving it.
    """

    def __init__(self, path: Path) -> None:
        super().__init__(f"{path} already exists.")
        self.path = path


def build_connection_config(
    *,
    host: str,
    username: str = "",
    password: str | None = "",
    api_key: str = "",
) -> QbitConfig:
    """Normalize raw inputs into a writable `QbitConfig`.

    A non-blank `api_key` is the credential, and `username` and `password`
    are then not read. `password=None` says that something else gives it:
    none is then written. Strips each value the way `load_qbit_config` does
    on read, and rejects anything that would not survive the write/read round
    trip.
    """
    if api_key.strip():
        return QbitConfig(
            host=_normalize(HOST_VARIABLE, host),
            api_key=validate_api_key(_normalize(API_KEY_VARIABLE, api_key)),
        )
    return QbitConfig(
        host=_normalize(HOST_VARIABLE, host),
        username=_normalize(USER_VARIABLE, username),
        password=(
            "" if password is None else _normalize(PASSWORD_VARIABLE, password)
        ),
    )


def _normalize(variable: str, value: str) -> str:
    normalized = require_non_blank(value, field_name=variable)
    for substring, description in _UNREPRESENTABLE_SUBSTRINGS:
        if substring in normalized:
            raise InvalidInputError(
                f"{variable} must not contain {description}: the value "
                "would not be read back unchanged."
            )
    return normalized


@dataclass(frozen=True)
class ConnectionAttempt:
    """One login attempt made with values not yet written anywhere.

    `detail` carries the failure reason to show, and stays `None` on
    success.
    """

    ok: bool
    detail: str | None = None


def try_connection(
    config: QbitConfig,
    *,
    client_factory: Callable[[QbitConfig], Any] | None = None,
) -> ConnectionAttempt:
    """Attempt one login, reporting failure instead of raising.

    Only the recognized unreachable/rejected outcomes become a failed
    attempt; anything else propagates as the programming defect it is,
    never as a connection problem. The factory is resolved at call time
    so both façades share one patchable seam.
    """
    factory = client_factory or create_qbit_client
    try:
        factory(config)
    except (QbitAuthenticationError, QbitConnectionError, OSError) as error:
        return ConnectionAttempt(ok=False, detail=failure_text(error))
    return ConnectionAttempt(ok=True)


def render_env_file(config: QbitConfig) -> str:
    """Render the exact env-file body for `config`."""
    values = {HOST_VARIABLE: config.host}
    if config.api_key:
        values[API_KEY_VARIABLE] = config.api_key
    else:
        values[USER_VARIABLE] = config.username
        if config.password:
            values[PASSWORD_VARIABLE] = config.password
    lines = [
        render_env_line(variable, value) for variable, value in values.items()
    ]
    return "\n".join(lines) + "\n"


def render_env_line(variable: str, value: str) -> str:
    """One env-file line, without its end."""
    return f"{variable}={_encode_value(value)}"


def _encode_value(value: str) -> str:
    """Quote a value so the env-file loader reads it back unchanged."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped.replace("${", _LITERAL_DOLLAR_BRACE)}"'


def read_env_file_to_replace(path: Path) -> tuple[str, str]:
    """The text of the env file a save is about to replace, its lines ended
    by `\\n`, and the line ending to write them back with; empty when nothing
    is there.

    Raises `OSError` when something is there whose lines a save could not
    keep: not a regular file, unreadable, or not UTF-8 text.
    """
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "", "\n"
    except PermissionError as error:
        # A folder that refuses even this look refuses the write too.
        raise PermissionError(
            _why_not_written(error) or error.strerror
        ) from error
    if not stat.S_ISREG(mode):
        raise OSError(f"{path} is not a regular file, so it was not replaced.")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise OSError(
            f"{path} is not valid UTF-8 text, so it was not replaced."
        ) from None
    except OSError as error:
        raise OSError(
            f"{path} cannot be read ({error.strerror}), so it was not "
            "replaced."
        ) from None
    # Under Windows the text write puts "\r\n" itself.
    crlf = os.linesep == "\n" and "\r\n" in text
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, "\r\n" if crlf else "\n"


def write_connection_env_file(
    target: Path,
    config: QbitConfig,
    *,
    force: bool = False,
    merge: Callable[[str, str], str] | None = None,
) -> Path:
    """Write `config` to `target` at `0600`, refusing to clobber.

    Raises `EnvFileExistsError` unless `force`. The text goes to a `0600`
    temporary file that then replaces the target: a file that was
    readable by others never holds the key, and a failed write keeps the
    old content. A target that is a symlink stays one: its destination is
    written. On Windows the mode restricts nobody (`write_private_text`).

    `merge` gets the text of the file being replaced and that of the
    connection, and returns what to write, with the line endings of that
    file; without it the connection is all the file holds. A file `merge`
    cannot be given (`read_env_file_to_replace`) raises `OSError` and stays
    as it is.

    A write that the folder or a mount refuses raises an `OSError` of the
    same class that names the folder and a way out.
    """
    # Unlike `Path.exists`, does not raise in a folder that cannot be entered:
    # the write does, and says so.
    if os.path.exists(target) and not force:
        raise EnvFileExistsError(target)

    try:
        target.parent.mkdir(
            mode=ENV_DIRECTORY_MODE, parents=True, exist_ok=True
        )
        try:
            destination = target.resolve() if target.is_symlink() else target
        except RuntimeError:  # a loop raises before Python 3.13 ...
            destination = target
        if destination.is_symlink():  # ... and resolves to a link from 3.13
            raise OSError("the connection file is a loop of symbolic links.")
        text = render_env_file(config)
        newline = "\n"
        if merge is not None:
            existing, newline = read_env_file_to_replace(destination)
            if existing:
                text = merge(existing, text)
        write_private_text(
            destination,
            text.replace("\n", newline),
            temp_prefix=".qbit-ops-env-",
        )
    except OSError as error:
        said = _why_not_written(error)
        if said is None:
            raise
        raise type(error)(said) from error
    return target


def _why_not_written(error: OSError) -> str | None:
    """Name the folder that refused the write and what can be done, or
    `None` when `error` says enough by itself."""
    way_out = f"set {HOST_VARIABLE} with {ANY_CREDENTIALS} in the environment."
    # A replacement has a destination; a file mounted on its own refuses it.
    if error.filename2 is not None and error.errno in (
        errno.EBUSY,
        errno.EXDEV,
    ):
        folder = Path(error.filename2).parent
        return (
            f"the file in {folder} cannot be replaced ({error.strerror}), as "
            f"a file mounted on its own cannot. Mount {folder} instead, or "
            f"{way_out}"
        )
    refused = (errno.EACCES, errno.EPERM, errno.EROFS)
    if error.filename is not None and error.errno in refused:
        folder = Path(error.filename).parent
        return (
            f"the folder {folder} cannot be written to ({error.strerror}), "
            "and the new file is created there. Make it writable, or "
            f"{way_out}"
        )
    return None


class MaskingKind(StrEnum):
    """How a configuration source outranks the file just written."""

    ENVIRONMENT = "environment"
    PROJECT_ENV_FILE = "project_env_file"
    EXPLICIT_ENV_FILE = "explicit_env_file"
    PASSWORD_COMMAND = "password_command"
    PASSWORD_COMMAND_OVER_KEY = "password_command_over_key"


@dataclass(frozen=True)
class MaskingSource:
    """One source that wins over the freshly written user env file."""

    kind: MaskingKind
    variable: str
    origin: str

    @property
    def message(self) -> str:
        """Name the winning source and what to do about it."""
        if self.kind is MaskingKind.ENVIRONMENT:
            return (
                f"{self.variable} is exported in this shell and takes "
                "precedence. This file will not be used for it until you "
                "unset it."
            )
        if self.kind is MaskingKind.PASSWORD_COMMAND:
            return (
                f"{self.variable} is set in {self.origin} and wins over the "
                "password saved in this file. Remove it to use that password."
            )
        if self.kind is MaskingKind.PASSWORD_COMMAND_OVER_KEY:
            return (
                f"{self.variable} is set in {self.origin}, so the API key "
                "saved in this file is not used. Remove it to use that key."
            )
        if self.kind is MaskingKind.PROJECT_ENV_FILE:
            return (
                f"{self.variable} is set in {self.origin} and takes "
                "precedence while you run qbit-ops from this directory."
            )
        return (
            f"{self.variable} points at {self.origin}, so qbit-ops reads "
            "that file instead of this one. Unset it to use the file just "
            "written."
        )


def detect_masking_sources(
    target: Path,
    *,
    environment: Mapping[str, str],
    explicit_env_file_variable: str,
    project_env_file: Path | None = None,
    project_env_variables: Sequence[str] = (),
    variables: Sequence[str] = CONNECTION_VARIABLES,
) -> tuple[MaskingSource, ...]:
    """Report every source that outranks `target`, most decisive first.

    Pure: the caller supplies the environment and the variables the
    project `.env` defines, this only classifies. An exported variable
    wins over both files, so it is reported even when an env-file
    override already bypasses `target` entirely.
    """
    sources: list[MaskingSource] = []

    explicit = (environment.get(explicit_env_file_variable) or "").strip()
    if explicit and Path(explicit).expanduser() != target:
        sources.append(
            MaskingSource(
                kind=MaskingKind.EXPLICIT_ENV_FILE,
                variable=explicit_env_file_variable,
                origin=explicit,
            )
        )

    for variable in variables:
        if variable in environment:
            sources.append(
                MaskingSource(
                    kind=MaskingKind.ENVIRONMENT,
                    variable=variable,
                    origin="this shell",
                )
            )

    if project_env_file is not None and project_env_file != target:
        for variable in variables:
            if variable in project_env_variables:
                sources.append(
                    MaskingSource(
                        kind=MaskingKind.PROJECT_ENV_FILE,
                        variable=variable,
                        origin=str(project_env_file),
                    )
                )

    return tuple(sources)

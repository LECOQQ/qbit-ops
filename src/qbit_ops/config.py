"""Load qBittorrent connection settings from the environment and env files."""

import atexit
import os
import re
import shlex
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path, PureWindowsPath
from typing import IO
from urllib.parse import urlsplit

from dotenv.main import DotEnv
from dotenv.parser import parse_stream
from dotenv.variables import parse_variables

from qbit_core.config import (
    ANY_CREDENTIALS,
    API_KEY_VARIABLE,
    CONNECTION_VARIABLES,
    HOST_VARIABLE,
    PASSWORD_COMMAND_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
    normalize_value,
    validate_api_key,
)
from qbit_core.errors import InvalidInputError
from qbit_core.features.connection_setup import (
    MaskingKind,
    MaskingSource,
    detect_masking_sources,
)

PROJECT_ENV_FILE = ".env"
SMALL_CAPS_TITLES_VARIABLE = "QBIT_OPS_SMALL_CAPS_TITLES"
APP_ENV_FILE_VARIABLE = "QBIT_OPS_ENV_FILE"
APP_CONFIG_DIR = "qbit-ops"
_COMMAND_TIMEOUT_SECONDS = 30
_COMMAND_OUTPUT_LIMIT = 64 * 1024
_KILL_WAIT_SECONDS = 5
COMMAND_REMOVED_WARNING = (
    f"The {PASSWORD_COMMAND_VARIABLE} line was removed from the file, "
    f"which named no {HOST_VARIABLE}."
)
# What `cmd.exe`, which reads the arguments of a batch file again, acts on.
_CMD_CHARACTERS = frozenset('&|<>^%!"\r\n')
# The only names a working-directory `.env` may set.
PROJECT_ENV_VARIABLES = (*CONNECTION_VARIABLES, SMALL_CAPS_TITLES_VARIABLE)
# What a file supplies under the rule of one instance. The password command
# is never set by a working-directory `.env`: entering a folder would then
# run a stranger's program.
_CONNECTION_NAMES = (*CONNECTION_VARIABLES, PASSWORD_COMMAND_VARIABLE)
# Read from the files, never written to `os.environ`.
_NEVER_EXPORTED = (*PROJECT_ENV_VARIABLES, PASSWORD_COMMAND_VARIABLE)
# The names that decide which file is read, or whether: no file may set
# them, or what is read would change from one pass to the next.
_FILE_CHOOSERS = (
    APP_ENV_FILE_VARIABLE,
    "XDG_CONFIG_HOME",
    "HOME",
    "PYTHON_DOTENV_DISABLED",
)
_DOTENV_OFF = {"1", "true", "t", "yes", "y"}  # PYTHON_DOTENV_DISABLED
# What makes a line one of `QBIT_HOST`, comments aside and in any case,
# whatever comes before the name (`set`, `$env:`, an invisible character):
# the name before any `=`, or an `=` or `:` right after it.
# A `${NAME}` reference, its default included, assigns nothing.
_HOST_ASSIGNED = rf"""[^#\n]*(?<!\w)(?<!\$\{{){HOST_VARIABLE}["'`\s]*[=:]"""
_HOST_LINE = re.compile(
    rf"[^#=\n]*(?<!\w){HOST_VARIABLE}(?![\w.-])|{_HOST_ASSIGNED}",
    re.IGNORECASE,
)
# The continuation lines of a quoted value may quote the name in passing:
# only an assignment there is judged.
_HOST_CONTINUATION = re.compile(
    rf"^{_HOST_ASSIGNED}", re.MULTILINE | re.IGNORECASE
)
# The only names a warning spells out; any other is counted. What reads as a
# name in a badly written file can be half of a secret.
_SHOWN_NAMES = frozenset(
    {
        *_NEVER_EXPORTED,
        "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
        "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "NETRC",
    }
)

# The connection names of the working-directory `.env` the last pass left
# unread because the shell provides some; whether
# `take_ignored_connection_variables` said so already.
_ignored_from_project: tuple[str, ...] = ()
_ignored_reported = False
# Per file whose QBIT_HOST does not name the exported instance, the names the
# last pass left aside; whether `take_ignored_connection_warning` said so.
_left_out: tuple[tuple[Path, tuple[str, ...]], ...] = ()
_left_out_reported = False
# The key half a login of the shell left out, in words; whether
# `take_ignored_connection_warning` said it.
_key_note = ""
_key_note_reported = False
# What the last pass added to `os.environ` from a file that can be read
# again: not the shell's, unless its value changed since.
_from_files: dict[str, str] = {}
# The host of the last pass, the instance those settings were read for.
_files_host = ""
# What `without_settings_of_another_instance` holds out of `os.environ`.
_held_aside: set[str] = set()
# The TUI reads and writes the records above from more than one thread.
_files_lock = threading.RLock()

# What each password command gave, (password, failure): one run per command,
# instance, user and process, as a password manager may prompt.
_command_runs: dict[tuple[str, tuple[str, ...], str], tuple[str, str]] = {}
_command_lock = threading.Lock()
# The commands under way, each with what its caller waits on, and whether the
# process is leaving: no command then outlives it.
_running: dict["subprocess.Popen[bytes]", threading.Event] = {}
_running_lock = threading.Lock()
_leaving = False


@contextmanager
def _one_pass() -> Iterator[None]:
    """Keep another thread out of the records until this pass is over."""
    with _files_lock:
        yield


__all__ = [
    "QbitConfig",
    "ConfigError",
    "WithheldCredentialsError",
    "load_qbit_config",
    "settings_for_a_try",
    "without_settings_of_another_instance",
    "get_user_env_file",
    "xdg_base_directory",
    "collect_masking_sources",
    "describe_connection_config_source",
    "load_small_caps_titles_preference",
    "shell_host_contradicts",
    "awaits_password_command",
    "with_password",
    "PasswordCommandError",
    "forget_failed_password_commands",
    "stop_password_commands",
    "describe_password_source",
    "take_ignored_connection_variables",
    "take_ignored_connection_warning",
    "unused_credential_variables",
]


class ConfigError(RuntimeError):
    """Report invalid or missing application configuration."""


class WithheldCredentialsError(ConfigError):
    """The credentials of a file are left out, its QBIT_HOST line not naming
    the exported instance. The message names no host and no value."""


class MissingVariablesError(ConfigError):
    """Every file was read; a variable the connection takes is not set."""


class PasswordCommandError(ConfigError):
    """The password command gave no password; it is not run again."""


def describe_config_error(error: ConfigError) -> str:
    """The one way a configuration error reads, on every surface."""
    return f"Configuration error: {error}"


@_one_pass()
def load_qbit_config(*, apply_settings: bool = True) -> QbitConfig:
    """Load qBittorrent configuration from `.env` and environment variables.

    `apply_settings=False` reads it and writes nothing to `os.environ`, for
    a caller that runs while a request may be under way. No command is run:
    a caller about to connect passes the result to `with_password`.
    """
    # One read of the files: a pipe gives its content once.
    resolution = _resolve()
    if resolution.refused is not None:
        raise ConfigError(
            f"{PASSWORD_COMMAND_VARIABLE} is set in {resolution.refused}, the "
            ".env of the current directory: it is never run from there, and "
            "nothing was run. Remove that line, or set the variable in the "
            f"environment or in {get_user_env_file()}."
        )
    values = (
        _load_env_files(resolution)
        if apply_settings
        else _connection_values(resolution)
    )

    missing_variables: list[str] = []
    host = _read_required_env(values, HOST_VARIABLE, missing_variables)
    api_key = normalize_value(values.get(API_KEY_VARIABLE, ""))
    if api_key:
        try:
            validate_api_key(api_key)
        except InvalidInputError as error:
            # A configuration fault, found before anything is sent. The
            # message never quotes the key.
            raise ConfigError(str(error)) from None
    username = password = command = ""
    if not api_key:
        username = _read_required_env(values, USER_VARIABLE, missing_variables)
        command = _password_command(resolution, values)
        if not command:
            password = _read_required_env(
                values, PASSWORD_VARIABLE, missing_variables
            )

    if missing_variables:
        variables = ", ".join(missing_variables)
        stand_in = (
            ""
            if api_key
            else f" {API_KEY_VARIABLE} can stand in for {USER_VARIABLE} "
            f"and {PASSWORD_VARIABLE}."
        )
        withheld = resolution.withheld
        if withheld is not None:
            raise WithheldCredentialsError(
                f"Missing required environment variable(s): {variables}. "
                f"The {HOST_VARIABLE} line of {withheld} does not name the "
                "exported instance, so the credentials of that file are not "
                "used. "
                f"Export them with {HOST_VARIABLE}, fix or remove that line, "
                f"or unset {HOST_VARIABLE} to go back to the files." + stand_in
            )
        raise MissingVariablesError(
            "Missing required environment variable(s): "
            f"{variables}. Run 'qbit-ops init' to create "
            f"{get_user_env_file()}, or set them in the environment."
            + stand_in
            + (f" {resolution.key_note}" if resolution.key_note else "")
        )

    if command:
        return _CommandConfig(
            host=host,
            username=username,
            command=command,
            origin=resolution.origin.get(PASSWORD_COMMAND_VARIABLE),
        )
    return QbitConfig(
        host=host, username=username, password=password, api_key=api_key
    )


@dataclass(frozen=True)
class _CommandConfig(QbitConfig):
    """A configuration whose password a command has yet to give."""

    command: str = field(default="", repr=False)
    origin: Path | None = None  # the file the command comes from


def _password_command(resolution: "_Resolution", values: dict[str, str]) -> str:
    """The command to take the password from; "" when `QBIT_PASSWORD` of the
    shell wins over it, or none is set."""
    exported = PASSWORD_VARIABLE not in resolution.added
    if exported and normalize_value(values.get(PASSWORD_VARIABLE, "")):
        return ""
    return normalize_value(values.get(PASSWORD_COMMAND_VARIABLE, ""))


def describe_password_source() -> str | None:
    """Where `load_qbit_config()` takes the password from, never what it is;
    `None` when a key is used or none is set."""
    resolution = _resolve()
    values = _connection_values(resolution)
    if normalize_value(values.get(API_KEY_VARIABLE, "")):
        return None
    name = PASSWORD_COMMAND_VARIABLE
    if not _password_command(resolution, values):
        name = PASSWORD_VARIABLE
        if not normalize_value(values.get(name, "")):
            return None
    return f"{name} in {resolution.origin.get(name, 'the environment')}"


def awaits_password_command(config: QbitConfig) -> bool:
    """Whether connecting with `config` takes running a command first."""
    return isinstance(config, _CommandConfig)


def with_password(config: QbitConfig) -> QbitConfig:
    """`config` with its password, running the password command when that is
    where it comes from. For a caller about to connect, and no other."""
    if not isinstance(config, _CommandConfig):
        return config
    return QbitConfig(
        host=config.host,
        username=config.username,
        password=_password_from_command(config),
    )


def _password_from_command(config: _CommandConfig) -> str:
    """What the command of `config` gives for its login, running it on the
    first call only."""
    command, origin = config.command, config.origin
    named = f"{PASSWORD_COMMAND_VARIABLE} in {origin or 'the environment'}"
    # A relative file is a file of the current directory.
    if origin is not None and not origin.is_absolute():
        raise ConfigError(
            f"{named} is not run: a relative path to a file follows the "
            "current directory."
        )
    # The same line may read something else for another instance or user.
    key = (command, _instance(config.host), config.username)
    with _command_lock:
        # Read once: `forget_failed_password_commands` takes no lock.
        result = _command_runs.get(key)
        if result is None:
            try:
                result = (_run_password_command(command), "")
            except ConfigError as error:
                result = ("", str(error))
            _command_runs[key] = result
    password, failure = result
    if failure:
        raise PasswordCommandError(f"{named}: {failure}")
    return password


def forget_failed_password_commands() -> None:
    """Let the next connection run again a command that failed: for a gesture
    of the user, never for an automatic retry."""
    # No lock: a command under way must not hold the caller back.
    for key, (_, failure) in list(_command_runs.items()):
        if failure:
            _command_runs.pop(key, None)


def stop_password_commands() -> None:
    """Kill the password commands under way and start no other: for a process
    on its way out."""
    global _leaving
    with _running_lock:
        _leaving = True
        for process, done in _running.items():
            done.set()
            with suppress(OSError):
                process.kill()


# A read abandoned on a thread would otherwise leave its command running.
atexit.register(stop_password_commands)


def _split_command(command: str, *, windows: bool) -> list[str]:
    """`command` as a program and its arguments, for no shell to read.

    Under Windows a backslash separates folders: it stays as written, and
    quotes alone group words."""
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if windows:
        lexer.escape = ""
    try:
        arguments = list(lexer)
    except ValueError:
        raise ConfigError(
            "it cannot be split into words: an open quote or a trailing "
            "backslash."
        ) from None
    if not arguments or not arguments[0].strip():
        raise ConfigError("it names no program.")
    # Never quoted: what holds a `=` may be a value.
    if "=" in arguments[0]:
        raise ConfigError(
            "its first word holds a `=`, as a variable assignment does, which "
            "only a shell reads."
        )
    return arguments


def _is_anchored(path: str) -> bool:
    """Whether `path` leads to the same place from any current directory:
    under Windows, that takes a drive or a share."""
    if os.name == "nt":
        return PureWindowsPath(path).is_absolute()
    return os.path.isabs(path)


def _find_program(program: str) -> str:
    """The file `program` names, never looked for in the current directory.

    A program that is not found is not quoted: it may be a secret set in its
    place."""
    if os.path.dirname(program):
        if _is_anchored(program):
            return program
        raise ConfigError(
            "its program is not run: give an absolute path, or a name found "
            "on PATH."
        )
    for directory in os.environ.get("PATH", os.defpath).split(os.pathsep):
        if _is_anchored(directory):
            found = shutil.which(os.path.join(directory, program))
            if found:
                return found
    raise ConfigError("its program was not found on PATH.")


def _read_output(
    stream: IO[bytes], output: bytearray, done: threading.Event
) -> None:
    """Read `stream` into `output` until it ends or passes the limit. The
    stream is closed here, by the one thread that reads it."""
    try:
        with stream:
            while len(output) <= _COMMAND_OUTPUT_LIMIT:
                chunk = os.read(stream.fileno(), _COMMAND_OUTPUT_LIMIT)
                if not chunk:
                    break
                output += chunk
    finally:
        done.set()


def _is_batch_file(executable: str) -> bool:
    """Whether Windows may run `executable` with `cmd.exe`: one part of the
    path named like a batch file is enough, as Windows resolves `..` and drops
    the dots and spaces a name ends with."""
    return any(
        part.rstrip(". ").lower().endswith((".cmd", ".bat"))
        for part in PureWindowsPath(executable).parts
    )


def _run_password_command(command: str) -> str:
    """The one line `command` prints. A `ConfigError` names at most the
    program: its arguments and everything it wrote may hold a secret."""
    arguments = _split_command(command, windows=os.name == "nt")
    program = arguments[0]
    executable = _find_program(program)
    if os.name == "nt" and _is_batch_file(executable):
        read_again = executable + "".join(arguments[1:])
        if not _CMD_CHARACTERS.isdisjoint(read_again):
            named = program if os.path.isfile(executable) else "its program"
            raise ConfigError(
                f"{named} is a batch file, which would read again a path or "
                'an argument holding & | < > ^ % ! " or a line end.'
            )
    # Not the current directory, which may be anyone's.
    home = Path.home()
    root = Path(os.path.abspath(os.sep))
    folder = home if home.is_absolute() and home.is_dir() else root
    done = threading.Event()
    with _running_lock:
        if _leaving:
            raise ConfigError("it was not run: qbit-ops is quitting.")
        try:
            # The user's own command, without a shell, never from a folder's
            # file.
            # nosemgrep
            process = subprocess.Popen(
                [executable, *arguments[1:]],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except (OSError, ValueError):
            # A program that is not there may be a secret set in its place.
            named = program if os.path.isfile(executable) else "its program"
            raise ConfigError(f"{named} could not be run.") from None
        _running[process] = done
    output = bytearray()
    deadline = time.monotonic() + _COMMAND_TIMEOUT_SECONDS
    try:
        assert process.stdout is not None
        threading.Thread(
            target=_read_output,
            args=(process.stdout, output, done),
            daemon=True,
        ).start()
        if not done.wait(_COMMAND_TIMEOUT_SECONDS):
            raise TimeoutError
        if _leaving:
            raise ConfigError(f"{program} was stopped: qbit-ops is quitting.")
        if len(output) > _COMMAND_OUTPUT_LIMIT:
            raise ConfigError(f"{program} printed more than 64 KiB.")
        process.wait(max(0, deadline - time.monotonic()))
    except (TimeoutError, subprocess.TimeoutExpired):
        raise ConfigError(
            f"{program} did not finish within {_COMMAND_TIMEOUT_SECONDS} "
            "seconds."
        ) from None
    finally:
        if process.poll() is None:
            # The system may refuse the kill, or not act on it.
            with suppress(OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait(_KILL_WAIT_SECONDS)
        with _running_lock:
            del _running[process]
    return _printed_line(program, process.returncode, output)


def _printed_line(program: str, code: int, output: bytearray) -> str:
    """The password in the `output` of a `program` that ended with `code`."""
    if code != 0:
        ended = f"exited with code {code}"
        if code < 0:
            ended = f"was stopped by signal {-code}"
        raise ConfigError(f"{program} {ended}.")
    try:
        printed = output.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(
            f"{program} printed something that is not UTF-8 text."
        ) from None
    # One line ending goes; a space may be part of the password.
    for ending in ("\r\n", "\n", "\r"):
        if printed.endswith(ending):
            printed = printed.removesuffix(ending)
            break
    if not printed.strip():
        raise ConfigError(f"{program} printed no password.")
    if "\n" in printed or "\r" in printed:
        raise ConfigError(f"{program} printed more than one line.")
    return printed


def shell_host_contradicts(host: str) -> bool:
    """Whether an exported `QBIT_HOST` names another instance than `host`.

    The shell wins over every file, so a connection to `host` could not be
    kept. An empty export names nothing.
    """
    exported = normalize_value(os.environ.get(HOST_VARIABLE, ""))
    return bool(exported) and _instance(exported) != _instance(host)


def _instance(host: str) -> tuple[str, ...]:
    """`host` as compared: the case of its name, a trailing slash, spaces
    around it and credentials in it do not tell two instances apart. A
    host, port or path holding a character whose case libraries do not all
    fold alike (non-ASCII, `%`) keeps the case of the name, and an address
    with a character that they read differently is compared as written."""
    spelled = normalize_value(host)
    if any(character in spelled for character in "\\\t\r\n?#"):
        return (spelled,)
    try:
        parts = urlsplit(spelled if "://" in spelled else f"//{spelled}")
    except ValueError:
        return (spelled,)
    server = parts.netloc.rpartition("@")[2]
    reached = server + parts.path
    if reached.isascii() and "%" not in reached:
        server = server.lower()
    return (parts.scheme, server, parts.path.rstrip("/"))


def unused_credential_variables() -> tuple[str, ...]:
    """The login variables that are set while a key is used.

    The key wins over them; names only, never a value.
    """
    values = _load_env_files()
    if not normalize_value(values.get(API_KEY_VARIABLE, "")):
        return ()
    return tuple(
        name
        for name in (
            USER_VARIABLE,
            PASSWORD_VARIABLE,
            PASSWORD_COMMAND_VARIABLE,
        )
        if normalize_value(values.get(name, ""))
    )


def load_small_caps_titles_preference() -> bool:
    """Whether TUI window titles should use Unicode small capitals.

    A setting, not a probe: no process can read the terminal's font, so
    the only honest switch is one the operator throws. Off by default --
    the letter-spaced capitals need no glyph a font might be missing,
    and `qbit-ops doctor` explains what opting in requires.
    """
    value = _load_env_files().get(SMALL_CAPS_TITLES_VARIABLE, "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class _Resolution:
    """What the env files add to the shell's environment."""

    added: dict[str, str]  # what the files supply (the shell wins)
    origin: dict[str, Path]  # the file each of them comes from
    source: Path | None  # the file that supplied a connection value
    # Whether the user file, or the named one, was there to read.
    trusted_read: bool
    project_file: Path | None  # the `.env` of the current directory
    project_names: tuple[str, ...]  # connection names it supplied
    ignored: tuple[str, ...]  # connection names it carried, left unread
    # The file whose credentials were left out, `_leaves_aside` saying so.
    withheld: Path | None
    # Every name each such file would have supplied.
    left_out: tuple[tuple[Path, tuple[str, ...]], ...]
    # What to say of a file's key half a login of the shell leaves out.
    key_note: str
    refused: Path | None  # a folder's `.env` that sets a password command


def _for_another_instance(
    values: dict[str, str | None], unread_host_line: bool, host: str
) -> bool:
    """Whether a file is not one for `host`. One with no `QBIT_HOST` line
    names no instance; an empty or unread line does not show that the file
    is for `host`."""
    if unread_host_line:
        return True
    if HOST_VARIABLE not in values:
        return False
    return _instance(values[HOST_VARIABLE] or "") != _instance(host)


def _leaves_aside(
    values: dict[str, str | None], unread_host_line: bool, tried: str
) -> bool:
    """Whether the exported host, or the one being tried, rules a file
    out."""
    exported = normalize_value(os.environ.get(HOST_VARIABLE, ""))
    return any(
        _for_another_instance(values, unread_host_line, host)
        for host in (exported, tried)
        if host
    )


@_one_pass()
def _resolve(tried: str = "") -> _Resolution:
    """Resolve the configuration; loading, `doctor` and `init` read this.

    Nothing is written; the shell's value of a variable wins over a file's.
    Only the user file and `QBIT_OPS_ENV_FILE` (set by the shell) may set
    any variable; the working-directory `.env` is cut to
    `PROJECT_ENV_VARIABLES`, is not interpolated, and is not read for the
    four connection variables once the shell provides any of them (see
    `take_ignored_connection_variables`). A password command in it is
    recorded as `refused`, never supplied; elsewhere the command follows the
    rules of the connection variables.

    The four connection variables are claimed atomically by the first
    default file with a non-empty value for any of them; a later file never
    fills in the rest, and a file with only empty ones takes nothing.
    Composing them key-by-key would let an incidental `.env` in the working
    directory redefine QBIT_HOST alone and have the real credentials
    (QBIT_API_KEY, or QBIT_USER and QBIT_PASSWORD) filled in from the
    trusted user file -- silently redirecting them to another host.

    With a host exported, a file whose QBIT_HOST names another instance, is
    empty or cannot be read supplies nothing at all: its credentials,
    certificate and proxy settings may belong to another instance. A file
    with no QBIT_HOST line names none. `tried`, a host about to be tried,
    rules files out in the same way.
    """
    added: dict[str, str] = {}
    origin: dict[str, Path] = {}
    project_file: Path | None = None
    ignored: list[str] = []
    withheld: Path | None = None
    left_out: list[tuple[Path, tuple[str, ...]]] = []
    refused: Path | None = None

    # A key from a file never wins over a login the shell provides: the
    # shell outranks every file.
    shell_login = [
        name
        for name in (
            USER_VARIABLE,
            PASSWORD_VARIABLE,
            PASSWORD_COMMAND_VARIABLE,
        )
        if (os.environ.get(name) or "").strip()
    ]
    key_file: Path | None = None  # the file whose key this leaves out

    def take(
        env_file: Path,
        values: dict[str, str | None],
        connection: bool,
        elsewhere: bool,
    ):
        nonlocal withheld, key_file
        if elsewhere:
            names = tuple(
                name
                for name, value in values.items()
                if (value or "").strip()
                and not _set_by_the_shell(name)
                and _environment_name(name) not in _FILE_CHOOSERS
            )
            if connection and any(n in _CONNECTION_NAMES for n in names):
                withheld = env_file
            left_out.append((env_file, names))
            return
        for name, value in values.items():
            if (
                value is None
                or _set_by_the_shell(name)
                or name in added
                or _environment_name(name) in _FILE_CHOOSERS
                or (name in _CONNECTION_NAMES and not connection)
            ):
                continue
            if name == API_KEY_VARIABLE and shell_login:
                # Half a login is no credential of its own: say what it cost.
                whole = USER_VARIABLE in shell_login and len(shell_login) > 1
                if not whole and value.strip():
                    key_file = env_file
                continue
            added[name], origin[name] = value, env_file

    explicit_env_file = os.environ.get(APP_ENV_FILE_VARIABLE)
    if explicit_env_file:
        # As `load_dotenv(override=False)` reads it: the shell wins in
        # interpolation, and `PYTHON_DOTENV_DISABLED` turns it off.
        env_file = Path(explicit_env_file).expanduser()
        off = os.environ.get("PYTHON_DOTENV_DISABLED", "").casefold()
        values, unread_host_line = (
            ({}, False)
            if off in _DOTENV_OFF
            else _read_env_file(env_file, override=False)
        )
        elsewhere = _leaves_aside(values, unread_host_line, tried)
        take(env_file, values, True, elsewhere)
        trusted_read = _file_mode(env_file) != 0
    else:
        trusted_read = False
        claimed = False
        user_env_file = get_user_env_file()
        shell_provides_connection = any(
            (os.environ.get(name) or "").strip() for name in _CONNECTION_NAMES
        )
        for env_file in _default_files_to_read():
            with _readable(env_file):
                present = stat.S_ISREG(_file_mode(env_file))
            if not present:
                continue
            if env_file == user_env_file:
                trusted_read = True
                values, unread_host_line = _read_env_file(env_file)
                elsewhere = _leaves_aside(values, unread_host_line, tried)
            else:
                project_file = env_file
                values, unread_host_line = _read_project_env(env_file)
                command = values.pop(PASSWORD_COMMAND_VARIABLE, None)
                if (command or "").strip():
                    refused = env_file
                # Before its connection names are dropped, the host with them.
                elsewhere = _leaves_aside(values, unread_host_line, tried)
                if shell_provides_connection:
                    # A line without `=` carries nothing; `QBIT_USER=` does.
                    ignored += [
                        name
                        for name in CONNECTION_VARIABLES
                        if values.pop(name, None) is not None
                    ]
            claims = not claimed and any(
                (values.get(name) or "").strip() for name in _CONNECTION_NAMES
            )
            claimed = claimed or claims
            take(env_file, values, claims, elsewhere)
    supplied = [name for name in _CONNECTION_NAMES if name in added]
    return _Resolution(
        added=added,
        origin=origin,
        source=next((origin[n] for n in supplied if added[n].strip()), None),
        trusted_read=trusted_read,
        project_file=project_file,
        project_names=tuple(n for n in supplied if origin[n] == project_file),
        ignored=tuple(ignored),
        withheld=withheld,
        left_out=tuple(left_out),
        refused=refused,
        key_note=(
            ""
            if key_file is None
            else f"{API_KEY_VARIABLE} of {key_file} is not used: the "
            f"environment provides {shell_login[0]}, and what the shell sets "
            f"wins over a file. Unset {shell_login[0]} to use the key."
        ),
    )


def _environment_name(name: str) -> str:
    """`name` as `os.environ` holds it: in upper case under Windows, where
    the spellings of one name are one variable."""
    return os.environ.decodekey(os.environ.encodekey(name))


def _set_by_the_shell(name: str) -> bool:
    """Whether `os.environ` holds `name` other than as a file put it there."""
    given = _from_files.get(_environment_name(name))
    return name in os.environ and os.environ[name] != given


def _connection_values(resolution: _Resolution) -> dict[str, str]:
    """The values of `_NEVER_EXPORTED`, once every name and value a file
    gives has been found to be one an environment takes."""
    for name, value in resolution.added.items():
        origin = resolution.origin[name]
        if "=" in name or "\0" in name:
            raise ConfigError(f"A variable name in {origin} cannot be set.")
        if "\0" in value:
            # An unknown name may be part of a secret split over two lines.
            shown = name if name in _SHOWN_NAMES else "A variable"
            raise ConfigError(f"{shown} in {origin} holds a NUL byte.")
    values = {
        name: os.environ[name] for name in _NEVER_EXPORTED if name in os.environ
    }
    values.update(
        (name, value)
        for name, value in resolution.added.items()
        if name in _NEVER_EXPORTED
    )
    return values


@_one_pass()
def _load_env_files(resolution: _Resolution | None = None) -> dict[str, str]:
    """Resolve the configuration; return the values of `_NEVER_EXPORTED`.

    Those names are never written to `os.environ`, so for them it is always
    the shell's. The other variables of the trusted files (a proxy,
    a certificate bundle...) are added to it unless the shell has them, and
    leave it once no file gives them.
    A NUL byte or a name no environment takes is refused before anything is
    written.
    """
    global _ignored_from_project, _left_out, _key_note, _files_host
    resolution = resolution or _resolve()
    _ignored_from_project = resolution.ignored
    # A later read of a pipe is empty: keep what may still be to say.
    _left_out = resolution.left_out or _left_out
    _key_note = resolution.key_note or _key_note
    values = _connection_values(resolution)
    # By the name the environment gives each; the first spelling of one wins.
    given: dict[str, tuple[str, str]] = {}
    for name, value in resolution.added.items():
        key = _environment_name(name)
        if key not in _NEVER_EXPORTED:
            given.setdefault(key, (name, value))
    for name, value in _from_files.items():
        if name not in given and os.environ.get(name) == value:
            del os.environ[name]
    _from_files.clear()
    for key, (name, value) in given.items():
        # What a pipe gave cannot be read again: it stays.
        piped = resolution.origin[name].is_fifo()
        if piped or key not in _held_aside:
            os.environ[key] = value
        if not piped:
            _from_files[key] = value
    _files_host = normalize_value(values.get(HOST_VARIABLE, ""))
    return values


@contextmanager
def without_settings_of_another_instance(host: str) -> Iterator[None]:
    """Leave aside, while `host` is tried, what a file set for another
    instance; what the shell set stays.

    A load meanwhile brings none of it back, and afterwards only what a
    file still gives comes back.
    """
    with _files_lock:
        if _files_host and _instance(host) != _instance(_files_host):
            _held_aside.update(
                name
                for name, value in _from_files.items()
                if os.environ.get(name) == value
            )
        for name in _held_aside:
            os.environ.pop(name, None)
    try:
        yield
    finally:
        with _files_lock:
            for name in _held_aside & _from_files.keys():
                os.environ.setdefault(name, _from_files[name])
            _held_aside.clear()


@contextmanager
def settings_for_a_try(host: str) -> Iterator[None]:
    """While `host` is tried, the settings the files give it at that moment,
    `without_settings_of_another_instance`; then those of the instance in
    use again, and the records of its load with them. A file whose other
    lines `keep_other_lines` would not keep for `host` gives none.

    For a caller that holds the requests of that instance back meanwhile.
    When `host` is the instance in use and the files now name another one,
    or no file that could set them is there, its settings in use stay. A
    file that cannot be read changes nothing, and a pipe, which gives its
    content once, is not read again.
    """
    global _files_host, _ignored_from_project, _left_out, _key_note
    with _files_lock:
        environment = dict(os.environ)
        from_files = dict(_from_files)
        records = (_files_host, _ignored_from_project, _left_out, _key_note)
        named = os.environ.get(APP_ENV_FILE_VARIABLE)
        with suppress(ConfigError, OSError):
            if not (named and Path(named).expanduser().is_fifo()):
                resolution = _resolve()
                files_name = _connection_values(resolution).get(
                    HOST_VARIABLE, ""
                )
                # Under an exported host, a file for another one is left out;
                # a folder's `.env` could set no proxy or certificate anyway.
                another = (
                    any(
                        path != resolution.project_file
                        for path, _ in resolution.left_out
                    )
                    or not resolution.trusted_read
                    or _instance(files_name) != _instance(host)
                )
                if not (another and _instance(host) == _instance(records[0])):
                    _load_env_files(_resolve(host))
    try:
        with without_settings_of_another_instance(host):
            yield
    finally:
        with _files_lock:
            for name in from_files.keys() | _from_files.keys():
                if name in environment:
                    os.environ[name] = environment[name]
                else:
                    os.environ.pop(name, None)
            _from_files.clear()
            _from_files.update(from_files)
            _files_host, _ignored_from_project, _left_out, _key_note = records


def keep_other_lines(
    host: str,
    existing: str,
    connection: str,
    *,
    warnings: list[str] | None = None,
) -> str:
    """`connection` in place of the connection lines of `existing`, the
    other lines around it kept -- unless that file names another instance
    than `host`, or has a host line that was not read: then `connection`
    alone. A line `dotenv` cannot read is dropped, and so is the password
    command of a file that names no instance, which `warnings` is told.
    """
    bindings = list(parse_stream(StringIO(existing)))
    values = _resolved(
        ((b.key, b.value) for b in bindings if b.key is not None), True
    )
    if _for_another_instance(values, _has_unread_host_line(existing), host):
        return connection
    # Nothing ties that command to `host`: its password would be sent there.
    replaced = CONNECTION_VARIABLES
    if HOST_VARIABLE not in values:
        replaced += (PASSWORD_COMMAND_VARIABLE,)
        if warnings is not None and PASSWORD_COMMAND_VARIABLE in values:
            warnings.append(COMMAND_REMOVED_WARNING)
    parts: list[str] = []
    pending = connection
    for binding in bindings:
        text = binding.original.string
        if binding.key in replaced:
            # The blank lines above it stay.
            parts += [text[: len(text) - len(text.lstrip())], pending]
            pending = ""
        elif not binding.error:
            parts.append(text)
    kept = "".join(parts)
    if pending and kept and not kept.endswith("\n"):
        kept += "\n"
    return kept + pending


def _read_env_file(
    env_file: Path, *, interpolate: bool = True, override: bool = True
) -> tuple[dict[str, str | None], bool]:
    """The values of `env_file`, and whether one of its lines starts as a
    `QBIT_HOST` one without having been read as one: an open quote, stray
    text, or a quote opened above it. Read once, as a pipe gives it once."""
    with _readable(env_file):
        text = _file_text(env_file)
    written = DotEnv(None, stream=StringIO(text), interpolate=False).parse()
    values = _resolved(written, override) if interpolate else dict(written)
    return values, _has_unread_host_line(text)


def _has_unread_host_line(text: str) -> bool:
    return any(
        binding.key != HOST_VARIABLE
        and _names_the_host(binding.original.string)
        for binding in parse_stream(StringIO(text))
    )


def _names_the_host(lines: str) -> bool:
    """Whether what `dotenv` read as one binding holds a `QBIT_HOST` line."""
    first, _, continuation = lines.lstrip().partition("\n")
    return bool(
        _HOST_LINE.match(first) or _HOST_CONTINUATION.search(continuation)
    )


def _resolved(
    written: Iterable[tuple[str, str | None]], override: bool
) -> dict[str, str | None]:
    """`dotenv`'s `${NAME}` resolution, over the shell and this file alone:
    what an earlier pass added to `os.environ` is not the shell's."""
    shell: dict[str, str | None] = {
        name: value
        for name, value in os.environ.items()
        if _set_by_the_shell(name)
    }
    values: dict[str, str | None] = {}
    known = dict(shell)
    for name, value in written:
        if value is not None:
            value = "".join(
                atom.resolve(known) for atom in parse_variables(value)
            )
        values[name] = value
        if override or name not in shell:
            known[name] = value
    return values


def _file_mode(env_file: Path) -> int:
    """What is at `env_file`, 0 when nothing is. A loop of links or a folder
    that cannot be searched raises: the file may well be there."""
    try:
        return env_file.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 0


def _file_text(env_file: Path) -> str:
    """The text of `env_file`; a path that is neither a file nor a pipe
    holds nothing, as `dotenv` has it."""
    mode = _file_mode(env_file)
    if not (stat.S_ISREG(mode) or stat.S_ISFIFO(mode)):
        return ""
    return env_file.read_text(encoding="utf-8")


def _read_project_env(env_file: Path) -> tuple[dict[str, str | None], bool]:
    """`_read_env_file`, cut to what a working-directory `.env` may set.

    A working-directory `.env` belongs to whatever project the shell
    happens to be in. It may only set qbit-ops variables: `HTTP_PROXY`,
    `REQUESTS_CA_BUNDLE` or the certificate opt-out would otherwise steer
    where the login is sent. `${NAME}` in it would splice the shell's own
    variables into a value this process then sends credentials to, so it
    stays literal. Loading, `doctor` and `init` all read it through here.
    """
    values, unread_host_line = _read_env_file(env_file, interpolate=False)
    return {
        variable: value
        for variable, value in values.items()
        # The password command comes through to be refused.
        if variable in _NEVER_EXPORTED
    }, unread_host_line


@contextmanager
def _readable(env_file: Path) -> Iterator[None]:
    """Turn a file that is not UTF-8 text, or cannot be read, into a
    `ConfigError` naming it.

    What the file holds stays out of the message: it may be a secret."""
    try:
        yield
    except UnicodeDecodeError:
        raise ConfigError(f"{env_file} is not valid UTF-8 text.") from None
    except OSError:
        raise ConfigError(f"{env_file} cannot be read.") from None


def take_ignored_connection_variables() -> tuple[str, ...]:
    """Names of the connection variables the project `.env` carried and
    that were not read because the environment already provides some.

    Returns them once per process, then nothing, so a caller can warn
    without repeating itself across the several `_load_env_files` passes.
    """
    global _ignored_reported
    if _ignored_reported:
        return ()
    _ignored_reported = bool(_ignored_from_project)
    return _ignored_from_project


def take_ignored_connection_warning() -> str | None:
    """What to say, once, about configuration left unused: the connection
    names of the working directory's `.env`, what a file holds whose
    QBIT_HOST does not name the exported instance, and a file's key that
    half a login of the shell leaves out. `None` when there is nothing to
    say. Known names and a count of the others, never a value."""
    global _left_out_reported, _key_note_reported
    sentences: list[str] = []
    names = take_ignored_connection_variables()
    if names:
        sentences.append(
            f"{', '.join(names)} in the .env of the current directory "
            "was not read: the environment already provides a connection "
            f"variable. Export {HOST_VARIABLE} with {ANY_CREDENTIALS} "
            f"together, or point {APP_ENV_FILE_VARIABLE} at a file."
        )
    if not _left_out_reported:
        parts: list[str] = []
        for env_file, left_out in _left_out:
            listed = ", ".join(n for n in left_out if n in _SHOWN_NAMES)
            others = sum(n not in _SHOWN_NAMES for n in left_out)
            if others:
                counted = f"{others} other{'s' if others > 1 else ''}"
                listed = f"{listed} and {counted}" if listed else counted
            if listed:
                parts.append(f"{listed} in {env_file}")
        _left_out_reported = bool(parts)
        if parts:
            sentences.append(
                f"Not used, the file's {HOST_VARIABLE} not naming the "
                f"exported instance: {'; '.join(parts)}. Export what this "
                "instance needs, fix or remove that line, or unset "
                f"{HOST_VARIABLE}."
            )
    if _key_note and not _key_note_reported:
        _key_note_reported = True
        sentences.append(_key_note)
    return " ".join(sentences) or None


def _forget_project_env_history() -> None:
    """Reset what earlier passes recorded; for tests."""
    global _ignored_from_project, _ignored_reported
    global _left_out, _left_out_reported, _key_note, _key_note_reported
    global _files_host, _leaving
    _key_note, _key_note_reported = "", False
    _command_runs.clear()
    _leaving = False
    _from_files.clear()
    _held_aside.clear()
    _files_host = ""
    _ignored_from_project = ()
    _ignored_reported = False
    _left_out = ()
    _left_out_reported = False


def _get_default_env_files() -> list[Path]:
    """Return default env files from local project and user config locations.

    Tests must isolate `HOME`/`XDG_CONFIG_HOME` and the working directory,
    or this can resolve a real `.env` and hit a live qBittorrent instance.
    """
    try:
        folder = Path.cwd()
    except OSError:  # deleted: the relative name then finds nothing
        folder = Path()
    return [folder / PROJECT_ENV_FILE, get_user_env_file()]


def _default_files_to_read() -> list[Path]:
    """The default env files, the user file alone when the current
    directory's `.env` is that same file."""
    project_file, user_file = _get_default_env_files()
    try:
        same = project_file.samefile(user_file)
    except OSError:
        same = False
    return [user_file] if same else [project_file, user_file]


def get_user_env_file() -> Path:
    """Return the user-level qbit-ops env file path."""
    config_home = xdg_base_directory("XDG_CONFIG_HOME", ".config")
    return config_home / APP_CONFIG_DIR / PROJECT_ENV_FILE


def xdg_base_directory(variable: str, fallback: str) -> Path:
    """The XDG base directory `variable` names, else `~/<fallback>`.

    The specification has a relative value ignored: it would follow the
    working directory. `~` is expanded first.
    """
    configured = Path(os.path.expanduser(os.environ.get(variable, "")))
    return configured if configured.is_absolute() else Path.home() / fallback


def describe_connection_config_source() -> Path | None:
    """Name the file that supplied a connection value `load_qbit_config()`
    uses: the first of the files `_resolve` reads that did.

    `None` means no file did: the values (if any) all came from the
    shell, even when a complete file exists.
    """
    return _resolve().source


def collect_masking_sources(target: Path) -> tuple[MaskingSource, ...]:
    """Report which live configuration sources outrank `target`.

    The shell's environment and what `_resolve` finds in the current
    directory's `.env` are handed to `detect_masking_sources` for
    classification. A snapshot, not a prediction -- a shell opened later
    with different exports is not covered. A file that cannot be read is
    not a source it can report: it is left out, so a save that succeeded
    does not end in an error.
    """
    try:
        resolution = _resolve()
        project_file, project_names = (
            resolution.project_file,
            resolution.project_names,
        )
        over_password = _command_over_saved_password(resolution, target)
    except ConfigError:
        project_file, project_names, over_password = None, (), ()
    return over_password + detect_masking_sources(
        target,
        environment=os.environ,
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
        project_env_file=project_file,
        project_env_variables=project_names,
    )


def _command_over_saved_password(
    resolution: _Resolution, target: Path
) -> tuple[MaskingSource, ...]:
    """The password command that takes the place of what was just saved in
    `target`, a password or an API key, if one is set."""
    values = _connection_values(resolution)
    if normalize_value(values.get(API_KEY_VARIABLE, "")):
        return ()
    if not _password_command(resolution, values):
        return ()
    origin = resolution.origin.get(PASSWORD_COMMAND_VARIABLE)
    if origin not in (None, target):
        return ()
    saved, _ = _read_env_file(target)
    kind = MaskingKind.PASSWORD_COMMAND
    if normalize_value(saved.get(API_KEY_VARIABLE) or ""):
        kind = MaskingKind.PASSWORD_COMMAND_OVER_KEY
    return (
        MaskingSource(
            kind=kind,
            variable=PASSWORD_COMMAND_VARIABLE,
            origin="this shell" if origin is None else str(origin),
        ),
    )


def _read_required_env(
    values: dict[str, str], name: str, missing_variables: list[str]
) -> str:
    """Read a resolved value and track missing ones."""
    value = normalize_value(values.get(name, ""))
    if not value:
        missing_variables.append(name)
    return value

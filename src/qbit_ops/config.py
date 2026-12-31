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
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from functools import lru_cache, partial
from io import StringIO
from pathlib import Path, PureWindowsPath
from typing import IO
from urllib.parse import urlsplit

from dotenv.main import DotEnv
from dotenv.parser import Binding, parse_stream
from dotenv.variables import Variable, parse_variables

from qbit_core.config import (
    ANY_CREDENTIALS,
    API_KEY_VARIABLE,
    CONNECTION_VARIABLES,
    HOST_VARIABLE,
    PASSWORD_COMMAND_VARIABLE,
    PASSWORD_VARIABLE,
    QbitConfig,
    certificate_check_off_by,
    normalize_value,
    validate_api_key,
)
from qbit_core.errors import InvalidInputError
from qbit_core.features.connection_setup import (
    MaskingKind,
    MaskingSource,
    build_connection_config,
    detect_masking_sources,
    read_env_file_to_replace,
    render_env_file,
    render_env_line,
)
from qbit_core.features.hardlinks import (
    PathMap,
    add_path_pair,
    parse_path_map,
    without_path_pair,
)
from qbit_core.features.status import shown_host
from qbit_core.instances import (
    DEFAULT_INSTANCE_NAME,
    DEFAULT_INSTANCE_VARIABLE,
    INSTANCES_VARIABLE,
    InstanceVariables,
    declared_instances,
    default_instance,
    instance_variables,
    is_instance_variable,
    validate_instance_name,
)
from qbit_core.shared.private_file import write_private_text

# Kept for what will read every instance at once: no instance takes this name.
RESERVED_INSTANCE_NAME = "all"
PROJECT_ENV_FILE = ".env"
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
PROJECT_ENV_VARIABLES = CONNECTION_VARIABLES
# What a working-directory `.env` is read for; the password command comes
# through to be refused: entering a folder would otherwise run a stranger's
# program.
_PROJECT_READ = (*PROJECT_ENV_VARIABLES, PASSWORD_COMMAND_VARIABLE)
# The names that decide which file is read, or whether: no file may set
# them, or what is read would change from one pass to the next.
_FILE_CHOOSERS = (
    APP_ENV_FILE_VARIABLE,
    "XDG_CONFIG_HOME",
    "HOME",
    "PYTHON_DOTENV_DISABLED",
)
_DOTENV_OFF = {"1", "true", "t", "yes", "y"}  # PYTHON_DOTENV_DISABLED
# The connection settings of an installation with one instance.
_CONNECTION_NAMES = (*CONNECTION_VARIABLES, PASSWORD_COMMAND_VARIABLE)
# The only names a warning spells out; any other is counted. What reads as a
# name in a badly written file can be half of a secret.
_SHOWN_NAMES = frozenset(
    {
        *_PROJECT_READ,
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
# A quoted value, as it starts what follows the "=" of a line.
_QUOTED = re.compile(r"""^\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")
# A line that says which instances there are, or starts as one.
_LIST_LINE = re.compile(
    rf"\s*(?:export\s+)?'?(?:{INSTANCES_VARIABLE}|{DEFAULT_INSTANCE_VARIABLE})"
    r"(?![\w.-])",
    re.IGNORECASE,
)
# The TLS and proxy settings among them: one for every instance.
_SHARED_SETTINGS = tuple(sorted(_SHOWN_NAMES - set(_PROJECT_READ) - {"NETRC"}))

# The connection names of the working-directory `.env` the last pass left
# unread because the shell provides some; whether
# `take_ignored_connection_variables` said so already.
_ignored_from_project: tuple[str, ...] = ()
_ignored_reported = False
# Per file whose host does not name the exported instance, the names the last
# pass left aside and the variables of the instance read; whether
# `take_ignored_connection_warning` said so.
_left_out: tuple[tuple[Path, tuple[str, ...], InstanceVariables], ...] = ()
# The instance this process was asked for, `None` for the default one, and
# whether it is one about to be set up.
_selected: str | None = None
_selected_is_new = False
# The instances a command reads together, empty when it reads one.
_several: tuple[str, ...] = ()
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
_command_runs: dict[tuple[str, str, str], tuple[str, str]] = {}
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
    "instance_masking_sources",
    "describe_connection_config_source",
    "host_from_folder_file",
    "load_path_map",
    "save_path_pair",
    "forget_path_pair",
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
    "RESERVED_INSTANCE_NAME",
    "UnknownInstanceError",
    "select_instance",
    "select_instances",
    "selected_instances",
    "reading_instance",
    "named_instance",
    "selected_instance",
    "keep_default_name",
    "unused_secret_reason",
    "with_saved_command",
    "check_selected_instance",
    "trusted_env_file",
    "listed_instances",
    "instance_host_variable",
    "InstanceSummary",
    "describe_instances",
    "IgnoredLine",
    "describe_ignored_lines",
    "load_instance_config",
    "load_saved_instance",
    "InstanceEdit",
    "InstanceExistsError",
    "validate_new_instance_name",
    "check_instance_save",
    "plan_instance_save",
    "plan_instance_rename",
    "plan_instance_removal",
    "plan_default_instance",
    "check_instance_list",
    "check_env_file_replaceable",
    "common_settings_in_use",
]


class ConfigError(RuntimeError):
    """Report invalid or missing application configuration."""


class UnknownInstanceError(ConfigError):
    """The instance asked for is not one of the configuration."""


class WithheldCredentialsError(ConfigError):
    """The credentials of a file are left out, its QBIT_HOST line not naming
    the exported instance. The message names no host and no value."""

    def __init__(self, message: str, *, variable: str, api_key: bool) -> None:
        super().__init__(message)
        #: The host variable of the instance read, and whether the file left
        #: out holds an API key for it.
        self.variable = variable
        self.api_key = api_key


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
    _refuse_unread_shell_connection(resolution)
    values = (
        _load_env_files(resolution)
        if apply_settings
        else _connection_values(resolution)
    )

    names = resolution.names
    missing_variables: list[str] = []
    host = _read_required_env(values, names.host, missing_variables)
    api_key = normalize_value(values.get(names.api_key, ""))
    if api_key:
        try:
            validate_api_key(api_key)
        except InvalidInputError as error:
            # A configuration fault, found before anything is sent. The
            # message never quotes the key.
            raise ConfigError(
                str(error).replace(API_KEY_VARIABLE, names.api_key)
            ) from None
    username = password = command = ""
    if not api_key:
        username = _read_required_env(values, names.user, missing_variables)
        command = _password_command(resolution, values)
        if not command:
            password = _read_required_env(
                values, names.password, missing_variables
            )

    if missing_variables:
        variables = ", ".join(missing_variables)
        stand_in = (
            ""
            if api_key
            else f" {names.api_key} can stand in for {names.user} "
            f"and {names.password}."
        )
        withheld = resolution.withheld
        if withheld is not None:
            raise WithheldCredentialsError(
                f"Missing required environment variable(s): {variables}. "
                f"The {names.host} line of {withheld} does not name the "
                "exported instance, so the credentials of that file are not "
                "used. "
                f"Export them with {names.host}, fix or remove that line, "
                f"or unset {names.host} to go back to the files." + stand_in,
                variable=names.host,
                api_key=any(
                    path == withheld and names.api_key in unused
                    for path, unused, _ in resolution.left_out
                ),
            )
        init, written = "qbit-ops init", get_user_env_file()
        if names.host != HOST_VARIABLE:
            # With a name, `init` writes the file that lists the instances.
            init += f" --instance {resolution.name}"
            written = trusted_env_file()
        raise MissingVariablesError(
            "Missing required environment variable(s): "
            f"{variables}. Run '{init}' to create "
            f"{written}, or set them in the environment."
            + stand_in
            + (f" {resolution.key_note}" if resolution.key_note else "")
        )

    network = _network(resolution)
    try:
        certificate_check_off_by(network)
    except InvalidInputError as error:
        raise ConfigError(str(error)) from None
    if command:
        return _CommandConfig(
            host=host,
            username=username,
            network=network,
            command=command,
            variable=names.password_command,
            origin=resolution.origin.get(names.password_command),
        )
    return QbitConfig(
        host=host,
        username=username,
        password=password,
        api_key=api_key,
        network=network,
    )


def _refuse_unread_shell_connection(resolution: "_Resolution") -> None:
    """With no instance named, never drop a connection the shell gives: a
    command would go to the server of the file instead."""
    if _selected is not None:
        return
    unread = [
        variable
        for variable in _CONNECTION_NAMES
        if variable not in resolution.names.every
        and _set_by_the_shell(variable)
        and os.environ[variable].strip()
    ]
    if unread:
        them = "it" if len(unread) == 1 else "them"
        raise ConfigError(
            f"The shell sets {', '.join(unread)}, which the default instance, "
            f"{resolution.name}, does not read: nothing was sent. Unset "
            f"{them}, or pass --instance NAME to read an instance by name."
        )


@dataclass(frozen=True)
class _CommandConfig(QbitConfig):
    """A configuration whose password a command has yet to give."""

    command: str = field(default="", repr=False)
    origin: Path | None = None  # the file the command comes from
    variable: str = PASSWORD_COMMAND_VARIABLE


def _password_command(resolution: "_Resolution", values: dict[str, str]) -> str:
    """The command to take the password from; "" when the password of the
    shell wins over it, or none is set."""
    names = resolution.names
    exported = names.password not in resolution.added
    if exported and normalize_value(values.get(names.password, "")):
        return ""
    return normalize_value(values.get(names.password_command, ""))


def describe_password_source() -> str | None:
    """Where `load_qbit_config()` takes the password from, never what it is;
    `None` when a key is used or none is set."""
    resolution = _resolve()
    values = _connection_values(resolution)
    if normalize_value(values.get(resolution.names.api_key, "")):
        return None
    name = resolution.names.password_command
    if not _password_command(resolution, values):
        name = resolution.names.password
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
        network=config.network,
    )


def _password_from_command(config: _CommandConfig) -> str:
    """What the command of `config` gives for its login, running it on the
    first call only."""
    command, origin = config.command, config.origin
    named = f"{config.variable} in {origin or 'the environment'}"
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
    """Whether the exported host of the instance read or being set up names
    another server than `host`.

    The shell wins over every file, so a connection to `host` could not be
    kept. An empty export names nothing.
    """
    exported = normalize_value(_exported(instance_host_variable()))
    return bool(exported) and _instance(exported) != _instance(host)


@_one_pass()
def contradicting_host_variable(name: str, host: str) -> str | None:
    """The variable by which the shell names another server than `host` for
    the instance `name`, `None` when it does not. No other reader of the
    settings sees `name` as the selection meanwhile."""
    with reading_instance(name, new=True):
        if shell_host_contradicts(host):
            return instance_host_variable()
    return None


def unused_secret_reason(
    name: str, saved_as: str, host: str, *, with_key: bool
) -> str | None:
    """Why a password, or with `with_key` an API key, typed for the instance
    `name` would never be used once saved as `saved_as` for `host`; `None`
    when it would be, or when it cannot be told. The file is read as it
    stands, whether or not a change to it could be made."""
    values: dict[str, str | None] = {}
    text = ""
    with suppress(ConfigError, OSError):
        path = trusted_env_file()
        if path.is_fifo():
            return None
        if not (os.environ.get(APP_ENV_FILE_VARIABLE) and _dotenv_off()):
            values, text = _read_env_file(path)
    listing = _listing(values)
    saved = instance_variables(saved_as, listing)
    login = (saved.user, saved.password, saved.password_command)
    if with_key:
        first, others = saved.api_key, login
    else:
        first, others = saved.password, (saved.api_key, login[-1])
    # Even empty, the shell's value of the secret itself wins over a file's.
    winning = (
        [first] if first in os.environ and _set_by_the_shell(first) else []
    )
    winning += [variable for variable in others if _exported(variable).strip()]
    if winning:
        return (
            f"{winning[0]} is exported by this shell and wins over the file. "
            "Unset it, then start qbit-ops again."
        )
    if with_key or _set_by_the_shell(saved.password_command):
        # Empty, or it would have won: the shell turns the file's off.
        return None
    read = instance_variables(name, listing)
    command = normalize_value(values.get(read.password_command) or "")
    if not command or _command_removed(text, values, read, host):
        return None
    return (
        f"{read.password_command} gives this password: a typed one would not "
        "be used. Leave it empty, or remove that line from the settings file."
    )


@_one_pass()
def with_saved_command(
    name: str, host: str, user: str
) -> "_CommandConfig | None":
    """The connection to `host` as `user` when, once it is saved, a command
    gives the password of the instance `name`: that of the shell, or the one
    the settings file keeps; `None` when a password is to be typed."""
    path = trusted_env_file()
    skipped = os.environ.get(APP_ENV_FILE_VARIABLE) and _dotenv_off()
    if skipped or path.is_fifo():
        return None
    values, text = _read_env_file(path)
    names = instance_variables(name, _listing(values))
    variable = names.password_command
    exported = _set_by_the_shell(variable)
    command = _exported(variable) if exported else values.get(variable) or ""
    if not command.strip() or (
        not exported and _command_removed(text, values, names, host)
    ):
        return None
    asked = build_connection_config(host=host, username=user, password=None)
    if not exported:
        # It may read a line this connection changes, such as the user.
        with reading_instance(name, new=True):
            text = keep_other_lines(asked.host, text, render_env_file(asked))
        written = DotEnv(None, stream=StringIO(text), interpolate=False)
        command = _resolved(written.parse(), True).get(variable) or ""
    return _CommandConfig(
        host=asked.host,
        username=asked.username,
        command=normalize_value(command),
        variable=variable,
        origin=None if exported else path,
    )


def instance_host_variable() -> str:
    """The host variable of the instance read or being set up; `QBIT_HOST`
    when the instances cannot be told."""
    with suppress(ConfigError, OSError):
        if not _trusted_is_pipe():
            return _chosen(_trusted_listing())[1].host
    return HOST_VARIABLE


def select_instance(name: str | None, *, new: bool = False) -> None:
    """Read the settings of `name` from now on, `None` for the default one.

    `new` accepts a name the configuration does not list yet, for a caller
    about to set it up.
    """
    global _selected, _selected_is_new, _several
    _selected, _selected_is_new, _several = name, new, ()


@_one_pass()
def select_instances(value: str) -> None:
    """Read the instances `value` names from now on: `all`, or names
    separated by commas. One name alone is `select_instance`.

    Raises `ConfigError` for a name the configuration does not list, one
    given twice, or a list that cannot be read.
    """
    global _selected, _selected_is_new, _several
    if _trusted_is_pipe():
        raise ConfigError(
            f"{trusted_env_file()} is a pipe, which gives its content once: "
            "it serves one instance at a time."
        )
    names, _ = listed_instances()
    chosen = names
    if value != RESERVED_INSTANCE_NAME:
        chosen = tuple(part.strip() for part in value.split(","))
        for name in chosen:
            _require_listed(name, names)
        if len(set(chosen)) != len(chosen):
            raise ConfigError("An instance is named twice.")
    _selected_is_new = False
    _selected, _several = (
        (chosen[0], ()) if len(chosen) == 1 else (None, chosen)
    )


def selected_instances() -> tuple[str, ...]:
    """The instances to read together, empty when one is read."""
    return _several


@contextmanager
def reading_instance(name: str, *, new: bool = False) -> Iterator[None]:
    """Read the settings of `name`, one of several or, with `new`, one not
    listed yet, until the block ends."""
    global _selected, _selected_is_new
    previous = _selected, _selected_is_new
    _selected, _selected_is_new = name, new
    try:
        yield
    finally:
        _selected, _selected_is_new = previous


def named_instance() -> str | None:
    """The instance a command reads, by name, once the configuration lists
    instances; `None` without a list, or when it cannot be told."""
    with suppress(ConfigError, OSError):
        if not _trusted_is_pipe():
            listing = _trusted_listing()
            if declared_instances(listing):
                return _selected or default_instance(listing)
    return None


def selected_instance() -> str | None:
    """The instance asked for, `None` for the default one."""
    return _selected


@_one_pass()
def keep_default_name() -> None:
    """For a session started on one connection: once its file lists
    instances, that connection is the default name, whatever the default of
    the list."""
    global _selected
    if _selected is None and named_instance() is not None:
        _selected = DEFAULT_INSTANCE_NAME


def trusted_env_file() -> Path:
    """The file that may list instances: `QBIT_OPS_ENV_FILE`, else the user
    one. Never the `.env` of the current directory."""
    named = os.environ.get(APP_ENV_FILE_VARIABLE)
    return _named_path(named) if named else get_user_env_file()


def _named_path(named: str) -> Path:
    """The file `QBIT_OPS_ENV_FILE` names, its `~` expanded."""
    try:
        return Path(named).expanduser()
    except RuntimeError:
        raise ConfigError(
            f"{APP_ENV_FILE_VARIABLE} starts from the home directory of a "
            "user this system does not know."
        ) from None


def _listing(written: dict[str, str | None]) -> dict[str, str | None]:
    """What says which instances there are: a trusted file, under the shell."""
    shell = {n: v for n, v in os.environ.items() if _set_by_the_shell(n)}
    return {**written, **shell}


def _chosen(listing: dict[str, str | None]) -> tuple[str, InstanceVariables]:
    """The instance to read and its variables."""
    try:
        declared = declared_instances(listing)
        if RESERVED_INSTANCE_NAME in declared:
            raise ConfigError(
                f"{INSTANCES_VARIABLE} lists {RESERVED_INSTANCE_NAME!r}, a "
                "name kept for every instance at once: rename that instance."
            )
        if _selected is None:
            name = default_instance(listing)
        else:
            name = _selected
            known = declared or (DEFAULT_INSTANCE_NAME,)
            if name not in known and not _selected_is_new:
                raise UnknownInstanceError(
                    f"Unknown instance {name!r}; the instances are: "
                    f"{', '.join(known)}."
                )
    except InvalidInputError as error:
        raise ConfigError(str(error)) from None
    return name, instance_variables(name, listing)


def _trusted_listing() -> dict[str, str | None]:
    """What the trusted file and the shell say of the instances."""
    path = trusted_env_file()
    # A named file that `dotenv` is told to skip lists nothing.
    skipped = os.environ.get(APP_ENV_FILE_VARIABLE) and _dotenv_off()
    with _readable(path):
        there = not skipped and _file_mode(path)
        written, text = _read_env_file(path) if there else ({}, "")
    _refuse_unread_list(path, text)
    return _listing(written)


def _unread_list_line(text: str) -> int:
    """The number of the first line of `text` that would say which instances
    there are and that `dotenv` cannot read, 0 when there is none."""
    for binding in parse_stream(StringIO(text)):
        # No value: a name with no `=`, which would read as no list at all.
        if binding.error or binding.value is None:
            lines = binding.original.string.split("\n")
            for number, line in enumerate(lines, binding.original.line):
                if _LIST_LINE.match(line):
                    return number
    return 0


def _refuse_unread_list(path: Path, text: str) -> None:
    """Never read a file as if it listed nothing when its list is unread: a
    command would go to another instance. The line is not quoted."""
    if line := _unread_list_line(text):
        raise ConfigError(
            f"Line {line} of {path} says which instances there are and cannot "
            "be read: fix or remove it."
        )


@_one_pass()
def common_settings_in_use() -> tuple[str, ...]:
    """The names of the TLS and proxy settings that apply to any instance."""
    listing = _trusted_listing()
    return tuple(
        name for name in _SHARED_SETTINGS if (listing.get(name) or "").strip()
    )


@_one_pass()
def listed_instances() -> tuple[tuple[str, ...], str]:
    """The names of the instances and that of the default one."""
    listing = _trusted_listing()
    try:
        names = declared_instances(listing) or (DEFAULT_INSTANCE_NAME,)
        return names, default_instance(listing)
    except InvalidInputError as error:
        raise ConfigError(str(error)) from None


def check_selected_instance() -> None:
    """Raise `UnknownInstanceError` for a selection the configuration does
    not list, before anything else is read or sent.

    A pipe gives its content once: it is left to the load, which raises the
    same.
    """
    if _selected is None or _trusted_is_pipe():
        return
    names, _ = listed_instances()
    _require_listed(_selected, names)


def _require_listed(name: str, names: tuple[str, ...]) -> None:
    if name not in names:
        raise UnknownInstanceError(
            f"Unknown instance {name!r}; the instances are: "
            f"{', '.join(names)}."
        )


@dataclass(frozen=True)
class InstanceSummary:
    """One instance as it may be shown."""

    name: str
    default: bool
    host: str  # empty when none is set
    credentials: str  # which kind it authenticates with


def _port_reads(host: str) -> bool:
    """Whether the port of `host` is a number: anything else glued there may
    be a secret."""
    try:
        _ = urlsplit(host if "://" in host else f"//{host}").port
    except ValueError:
        return False
    return True


@_one_pass()
def describe_instances() -> tuple[InstanceSummary, ...]:
    """Every instance, with what a command reading it would use."""
    global _selected, _selected_is_new
    if _trusted_is_pipe():
        raise ConfigError(
            f"{trusted_env_file()} is a pipe, which gives its content once: "
            "its instances cannot be listed."
        )
    names, default = listed_instances()
    previous = (_selected, _selected_is_new)
    summaries = []
    try:
        for name in names:
            _selected, _selected_is_new = name, False
            resolution = _resolve()
            variables = resolution.names
            values = _connection_values(resolution)
            host, user, password, api_key, command = (
                normalize_value(values.get(variable) or "")
                for variable in variables.every
            )
            shown = shown_host(host) if host else ""
            # What is pasted on the line of a host may be a secret.
            if " " in host or not host.isprintable() or not _port_reads(host):
                shown = None
            if api_key:
                credentials = "API key"
            elif user and password:
                credentials = "user and password"
            elif user and command:
                credentials = "password command"
            else:
                credentials = "incomplete"
            summaries.append(
                InstanceSummary(
                    name,
                    name == default,
                    "(not shown)" if shown is None else shown,
                    credentials,
                )
            )
    finally:
        _selected, _selected_is_new = previous
    return tuple(summaries)


@_one_pass()
def load_instance_config(
    name: str, *, apply_settings: bool = False
) -> QbitConfig:
    """The connection settings of the instance `name`, the selection left
    as it is, and the settings of no other instance applied.
    `apply_settings` is that of `load_qbit_config`."""
    global _selected, _selected_is_new
    previous = (_selected, _selected_is_new)
    _selected, _selected_is_new = name, False
    try:
        return load_qbit_config(apply_settings=apply_settings)
    finally:
        _selected, _selected_is_new = previous


@_one_pass()
def load_saved_instance(name: str) -> QbitConfig:
    """The connection settings of `name`, just saved.

    The process takes the settings beside the connection only when every
    instance reads the same from the files, as a restart would then give. An
    exported host leaves a file aside for one instance and not for another;
    nothing is then written to `os.environ`.
    """
    read: dict[str, dict[str, str]] = {}
    for each in {name, *declared_instances(_trusted_listing())}:
        with reading_instance(each, new=True):
            given = _beside_the_connection(_resolve())
        read[each] = {key: value for key, (_, value) in given.items()}
    shared = all(other == read[name] for other in read.values())
    return load_instance_config(name, apply_settings=shared)


class InstanceExistsError(ConfigError):
    """The instance to save already has settings in the file."""


@dataclass(frozen=True)
class InstanceEdit:
    """A change to the file that holds the instances, not yet written."""

    path: Path
    changes: tuple[str, ...] = ()  # names only, never a value
    warnings: tuple[str, ...] = ()
    text: str | None = field(default=None, repr=False)  # None: no change
    newline: str = "\n"  # how the lines of the file end

    def apply(self) -> Path:
        """Replace the file at once, readable by its owner only; a failure
        leaves it as it was."""
        if self.text is None:
            return self.path
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # A link stays one: the file it names is written.
            destination = self.path.resolve()
            if destination.is_symlink():
                raise ConfigError(f"{self.path} is a loop of symbolic links.")
            write_private_text(
                destination,
                self.text.replace("\n", self.newline),
                temp_prefix=".qbit-ops-env-",
            )
        except (OSError, RuntimeError) as error:
            reason = getattr(error, "strerror", None) or "the write failed"
            raise ConfigError(
                f"Could not write {self.path}: {reason}."
            ) from None
        return self.path


@dataclass(frozen=True)
class _Editable:
    """The file that holds the instances, read whole."""

    path: Path
    text: str = field(repr=False)
    values: dict[str, str | None] = field(repr=False)
    names: tuple[str, ...]
    default: str
    newline: str = "\n"

    def has_settings(self, name: str) -> bool:
        return any(
            variable in self.values
            for variable in instance_variables(name, self.values).every
        )


def _refuse_unread_line(path: Path, bindings: Iterable[Binding]) -> None:
    """Raise `ConfigError` naming the first line `dotenv` cannot read."""
    for binding in bindings:
        if binding.error:
            written = binding.original.string
            blank = written[: len(written) - len(written.lstrip())]
            line = binding.original.line + blank.count("\n")
            raise ConfigError(
                f"Line {line} of {path} cannot be read: fix or remove it "
                "first."
            )


def _editable(pending: str | None = None) -> _Editable:
    """The file to change, or the text `pending` to be written in it. Refused
    when a change to it would have no effect, or when a line of it cannot be
    read: that line could belong to anyone."""
    path = trusted_env_file()
    for variable in (INSTANCES_VARIABLE, DEFAULT_INSTANCE_VARIABLE):
        if variable in os.environ and _set_by_the_shell(variable):
            raise ConfigError(
                f"{variable} is exported by this shell, which wins over "
                f"{path}: change it there, or unset it."
            )
    if os.environ.get(APP_ENV_FILE_VARIABLE) and _dotenv_off():
        raise ConfigError(f"PYTHON_DOTENV_DISABLED is set: {path} is not read.")
    with _readable(path):
        mode = _file_mode(path)
        if mode and not stat.S_ISREG(mode):
            raise ConfigError(f"{path} is not a regular file.")
        text = path.read_text(encoding="utf-8") if mode else ""
        # Both were read as "\n"; under Windows the write puts "\r" itself.
        crlf = mode and os.linesep == "\n" and b"\r\n" in path.read_bytes()
    if pending is not None:
        text = pending
    bindings = list(parse_stream(StringIO(text)))
    _refuse_unread_line(path, bindings)
    values = _resolved(
        ((b.key, b.value) for b in bindings if b.key is not None), True
    )
    try:
        names = declared_instances(values) or (DEFAULT_INSTANCE_NAME,)
        default = default_instance(values)
    except InvalidInputError as error:
        raise ConfigError(f"{error} Fix {path} first.") from None
    if RESERVED_INSTANCE_NAME in names:
        raise ConfigError(
            f"{INSTANCES_VARIABLE} lists {RESERVED_INSTANCE_NAME!r}, a name "
            f"kept for every instance at once: rename it in {path}."
        )
    newline = "\r\n" if crlf else "\n"
    return _Editable(path, text, values, names, default, newline)


def validate_new_instance_name(name: str) -> str:
    """Return `name` when an instance can take it, else raise."""
    validate_instance_name(name)
    if name == RESERVED_INSTANCE_NAME:
        raise InvalidInputError(
            f"{name!r} is kept for every instance at once: choose another "
            "name."
        )
    return name


def _check_together(names: tuple[str, ...], typed: str) -> None:
    """Refuse `names` when two of them would be read from the same variables,
    which the one `typed` on the command line brought about."""
    try:
        declared_instances({INSTANCES_VARIABLE: ",".join(names)})
    except InvalidInputError:
        raise ConfigError(
            f"The name {typed!r} reads the same variables as another "
            "instance; names must be unique."
        ) from None


def _rewrite(text: str, keys: dict[str, str | None]) -> str:
    """`text` with the lines of each name in `keys` removed for `None`, else
    given that other name. Every other line, comment and blank stays."""
    parts = []
    for binding in parse_stream(StringIO(text)):
        written = binding.original.string
        key = binding.key
        if key is None or _environment_name(key) not in keys:
            parts.append(written)
            continue
        new = keys[_environment_name(key)]
        if new is None:
            blank = len(written) - len(written.lstrip())
            parts.append(written[: written.rfind("\n", 0, blank) + 1])
        else:
            parts.append(written.replace(key, new, 1))
    return "".join(parts)


def _set_line(text: str, variable: str, value: str) -> str:
    """`text` with each `variable` line giving `value`, its comment kept, or
    a new line at the end."""
    line = render_env_line(variable, value)
    parts = []
    found = False
    for binding in parse_stream(StringIO(text)):
        written = binding.original.string
        if binding.key is None or _environment_name(binding.key) != variable:
            parts.append(written)
            continue
        found = True
        # The blank lines, the indent and any `export` stay.
        before = written[: written.index(binding.key)].removesuffix("'")
        # A quoted value may hold " #" itself.
        rest = _QUOTED.sub("", written.partition("=")[2], count=1)
        comment = re.search(r"[ \t]+#[^\n]*", rest)
        parts.append(f"{before}{line}{comment.group() if comment else ''}\n")
    new = "".join(parts)
    if not found:
        if new and not new.endswith("\n"):
            new += "\n"
        new += f"{line}\n"
    return new


def _takes_from(value: str, variables: Collection[str]) -> bool:
    """Whether `value`, as written, reads one of `variables`."""
    return any(
        isinstance(atom, Variable) and atom.name in variables
        for atom in parse_variables(value)
    )


def _refuse_references(
    text: str, touched: Collection[str], own: Collection[str] = ()
) -> None:
    """Refuse to change a setting that a line outside `own` takes its value
    from: that line would then read something else."""
    for binding in parse_stream(StringIO(text)):
        if binding.key is None or binding.value is None:
            continue
        if _environment_name(binding.key) in own:
            continue
        if _takes_from(binding.value, touched):
            written = binding.original.string
            blank = written[: len(written) - len(written.lstrip())]
            line = binding.original.line + blank.count("\n")
            raise ConfigError(
                f"Line {line} takes its value from a setting of this "
                "instance: write that value out first."
            )


def _instance_to_save(
    name: str, replacing: bool, pending: str | None = None
) -> _Editable:
    validate_new_instance_name(name)
    file = _editable(pending)
    if not replacing and file.has_settings(name):
        raise InstanceExistsError(
            f"{file.path} already holds the instance {name!r}."
        )
    if name not in file.names:
        _check_together((*file.names, name), name)
    names = instance_variables(name, file.values)
    # Before anything is asked; the host, not known yet, is checked at save.
    if names.host != HOST_VARIABLE or declared_instances(file.values):
        _refuse_shared_references(file.text, file.values, names, None)
    return file


@_one_pass()
def check_instance_save(name: str, *, replacing: bool) -> None:
    """Raise, before anything is asked, when `name` cannot be saved;
    `replacing` allows one that has settings already."""
    _instance_to_save(name, replacing)


@_one_pass()
def plan_instance_save(
    name: str,
    config: QbitConfig,
    *,
    replacing: bool,
    after: InstanceEdit | None = None,
) -> InstanceEdit:
    """The file with `config` as the connection of `name`, added to the
    instances if it is a new one; nothing of another instance changes.
    `after` is a change not yet written, which this one takes in."""
    global _selected, _selected_is_new
    file = _instance_to_save(name, replacing, after.text if after else None)
    declared = declared_instances(file.values)
    listed = declared
    if declared and name not in declared:
        listed = (*declared, name)
    elif not declared and name != DEFAULT_INSTANCE_NAME:
        # A connection already there stays, as the instance `default`.
        host = _listing(file.values).get(HOST_VARIABLE) or ""
        listed = (DEFAULT_INSTANCE_NAME, name) if host.strip() else (name,)
    existing = file.text
    if listed != declared:
        existing = _set_line(existing, INSTANCES_VARIABLE, ",".join(listed))
    warnings: list[str] = []
    previous = (_selected, _selected_is_new)
    _selected, _selected_is_new = name, True
    try:
        check_instance_list(file.path, existing, config.host)
        text = keep_other_lines(
            config.host,
            existing,
            render_env_file(config),
            warnings=warnings,
        )
    finally:
        _selected, _selected_is_new = previous
    return InstanceEdit(
        file.path, warnings=tuple(warnings), text=text, newline=file.newline
    )


@_one_pass()
def plan_instance_rename(old: str, new: str) -> InstanceEdit:
    """The file with the settings of `old` under the name `new`."""
    validate_new_instance_name(new)
    file = _editable()
    _require_listed(old, file.names)
    if new in file.names:
        raise ConfigError(f"There is already an instance {new!r}.")
    names = tuple(new if name == old else name for name in file.names)
    _check_together(names, new)
    source = instance_variables(old, file.values).settings
    target = instance_variables(new, {INSTANCES_VARIABLE: new}).settings
    taken = (*target, *instance_variables(new, file.values).settings)
    if new == DEFAULT_INSTANCE_NAME:
        taken += tuple(f"QBIT_DEFAULT_{v[len('QBIT_'):]}" for v in target)
    held = [variable for variable in taken if variable in file.values]
    if held:
        raise ConfigError(
            f"{file.path} already holds {', '.join(dict.fromkeys(held))}: "
            "remove these lines first."
        )
    moved: dict[str, str | None] = {
        a: b for a, b in zip(source, target, strict=True) if a in file.values
    }
    if not moved and old not in declared_instances(file.values):
        raise ConfigError(f"{file.path} holds no setting of {old!r}.")
    # The names they leave, and those they arrive under.
    _refuse_references(file.text, {*moved, *filter(None, moved.values())})
    text = _set_line(
        _rewrite(file.text, moved), INSTANCES_VARIABLE, ",".join(names)
    )
    if (file.values.get(DEFAULT_INSTANCE_VARIABLE) or "").strip() == old:
        text = _set_line(text, DEFAULT_INSTANCE_VARIABLE, new)
    return InstanceEdit(
        file.path,
        changes=(
            f"instance {old} becomes {new}",
            *(f"{a} becomes {b}" for a, b in moved.items()),
        ),
        warnings=tuple(
            f"{a} is exported by this shell: export it as {b} from now on."
            for a, b in zip(source, target, strict=True)
            if a in os.environ and _set_by_the_shell(a)
        ),
        text=text,
        newline=file.newline,
    )


@_one_pass()
def plan_instance_removal(name: str) -> InstanceEdit:
    """The file without the instance `name` and its settings."""
    file = _editable()
    _require_listed(name, file.names)
    others = tuple(other for other in file.names if other != name)
    if name == file.default and others:
        raise ConfigError(
            f"{name!r} is the default instance: choose another default first."
        )
    removed: dict[str, str | None] = {
        variable: None
        for variable in instance_variables(name, file.values).settings
        if variable in file.values
    }
    declared = declared_instances(file.values)
    if not removed and not declared:
        raise ConfigError(f"{file.path} holds no setting of {name!r}.")
    _refuse_references(file.text, removed, own=removed)
    keys = dict(removed)
    if not others:
        keys[INSTANCES_VARIABLE] = keys[DEFAULT_INSTANCE_VARIABLE] = None
    text = _rewrite(file.text, keys)
    if declared and others:
        text = _set_line(text, INSTANCES_VARIABLE, ",".join(others))
    # With no list left, the lines without a prefix are read once more.
    back = [
        variable
        for variable in (
            *_CONNECTION_NAMES,
            instance_variables(DEFAULT_INSTANCE_NAME, {}).path_map,
        )
        if declared
        and not others
        and variable in file.values
        and variable not in removed
    ]
    return InstanceEdit(
        file.path,
        changes=(
            f"instance {name} is removed",
            *(f"{variable} is removed" for variable in removed),
        ),
        warnings=(
            (
                f"With no instance listed, the {', '.join(back)} lines of "
                "the file are read again.",
            )
            if back
            else ()
        ),
        text=text,
        newline=file.newline,
    )


@_one_pass()
def plan_default_instance(name: str) -> InstanceEdit:
    """The file with `name` as the instance read when none is named."""
    file = _editable()
    _require_listed(name, file.names)
    if name == file.default:
        return InstanceEdit(file.path)
    return InstanceEdit(
        file.path,
        changes=(f"the default instance becomes {name}",),
        text=_set_line(file.text, DEFAULT_INSTANCE_VARIABLE, name),
        newline=file.newline,
    )


@_one_pass()
def save_path_pair(name: str | None, there: str, here: str) -> Path:
    """Write, in the settings file, that qBittorrent's folder `there` is
    `here` for the instance `name`, the selected one for `None`; its other
    folders and every other line stay. Return the file written.

    `ConfigError` when the file cannot take it, `InvalidInputError` for a
    path the setting cannot hold; nothing is then written."""
    return _save_path_map(name, partial(add_path_pair, there=there, here=here))


@_one_pass()
def forget_path_pair(name: str | None, there: str) -> Path:
    """Take out of the settings file where qBittorrent's folder `there` is,
    as `save_path_pair` writes it."""
    return _save_path_map(name, partial(without_path_pair, there=there))


def _save_path_map(name: str | None, change: Callable[[str, str], str]) -> Path:
    """Write what `change(value, variable)` makes of the setting."""
    file = _editable()
    name = name or _selected or file.default
    _require_listed(name, file.names)
    variable = instance_variables(name, _listing(file.values)).path_map
    if variable in os.environ and _set_by_the_shell(variable):
        raise ConfigError(
            f"{variable} is exported by this shell, which wins over "
            f"{file.path}: change it there, or unset it."
        )
    value = change(file.values.get(variable) or "", variable)
    text = (
        _set_line(file.text, variable, value)
        if value
        else _rewrite(file.text, {variable: None})
    )
    return InstanceEdit(file.path, text=text, newline=file.newline).apply()


_DEFAULT_PORTS = {"http": 80, "https": 443}


def instance_address(host: str) -> str | None:
    """The one form of every way to write the address of an instance.

    The case of its name, a final slash, the default port, a missing
    `http://`, spaces around it and credentials in it do not tell two
    instances apart. A host or path holding a character whose case
    libraries do not all fold alike (non-ASCII, `%`) keeps the case of the
    name. `None` for an address with a character that they read
    differently, or that does not read as one: it equals itself only.
    Compared, never shown: a misread address may hold a password.
    """
    value = normalize_value(host)
    spelled = value.removeprefix("//")
    if any(character in spelled for character in "\\\t\r\n?#"):
        return None
    if spelled != value and "://" in spelled:
        # `//http://nas` leads to a host named `http`.
        return None
    try:
        parts = urlsplit(spelled if "://" in spelled else f"http://{spelled}")
        port = parts.port
    except ValueError:
        return None
    server = parts.netloc.rpartition("@")[2]
    if port is not None or server.endswith(":"):
        server = server.rpartition(":")[0]
    if not server:
        return None
    reached = server + parts.path
    if reached.isascii() and "%" not in reached:
        server = server.lower()
    if port is not None and port != _DEFAULT_PORTS.get(parts.scheme):
        server = f"{server}:{port}"
    return f"{parts.scheme}://{server}{parts.path.rstrip('/')}"


def address_spellings(host: str) -> tuple[str, ...]:
    """The `instance_address` of `host`, then its other usual spellings: up
    to 0.11, qbit-ops kept separate files for them."""
    address = instance_address(host)
    if address is None:
        return ()
    parts = urlsplit(address)
    port = _DEFAULT_PORTS.get(parts.scheme)
    spellings = [address]
    if port is not None and parts.port is None:
        spellings.append(f"{parts.scheme}://{parts.netloc}:{port}{parts.path}")
    if parts.scheme == "http":
        spellings += [each.removeprefix("http://") for each in spellings]
    return tuple(spellings)


def _instance(host: str) -> str:
    return instance_address(host) or normalize_value(host)


def unused_credential_variables() -> tuple[str, ...]:
    """The login variables that are set while a key is used.

    The key wins over them; names only, never a value.
    """
    resolution = _resolve()
    values = _load_env_files(resolution)
    names = resolution.names
    if not normalize_value(values.get(names.api_key, "")):
        return ()
    return tuple(
        name
        for name in (names.user, names.password, names.password_command)
        if normalize_value(values.get(name, ""))
    )


@_one_pass()
def load_path_map(name: str | None = None) -> PathMap:
    """Where the folders of qBittorrent are here, for the instance `name`,
    the selected one for `None`; `ConfigError` for a value badly written.

    Read as the connection is, never from the `.env` of the current folder.
    """
    if _trusted_is_pipe():
        # A pipe gave its content to the connection: only the shell is left.
        read = name or _selected or DEFAULT_INSTANCE_NAME
        variable = instance_variables(read, {}).path_map
        value = _exported(variable)
    else:
        with reading_instance(name) if name else nullcontext():
            resolution = _resolve()
            variable = resolution.names.path_map
            value = _connection_values(resolution).get(variable, "")
    try:
        return parse_path_map(value, variable)
    except InvalidInputError as error:
        raise ConfigError(str(error)) from None


def path_map_variable() -> str:
    """The variable holding the path map of the instance being read."""
    if _trusted_is_pipe():
        read = _selected or DEFAULT_INSTANCE_NAME
        return instance_variables(read, {}).path_map
    return _resolve().names.path_map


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
    # Every name each such file would have supplied, and the variables of
    # the instance read.
    left_out: tuple[tuple[Path, tuple[str, ...], InstanceVariables], ...]
    # What to say of a file's key half a login of the shell leaves out.
    key_note: str
    refused: Path | None  # a folder's `.env` that sets a password command
    name: str  # the instance read
    names: InstanceVariables  # the variables it is read from
    listed: bool  # the instance read is one of a list


def _for_another_instance(
    values: dict[str, str | None],
    unread_host_line: bool,
    host: str,
    variable: str = HOST_VARIABLE,
) -> bool:
    """Whether a file is not one for `host`. One with no `variable` line
    names no server; an empty or unread line does not show that the file
    is for `host`."""
    if unread_host_line:
        return True
    if variable not in values:
        return False
    return _instance(values[variable] or "") != _instance(host)


def _leaves_aside(
    values: dict[str, str | None], text: str, tried: str, variable: str
) -> bool:
    """Whether the exported host of the instance read, or the one being
    tried, rules a file out."""
    exported = normalize_value(_exported(variable))
    unread = _has_unread_host_line(text, variable)
    return any(
        _for_another_instance(values, unread, host, variable)
        for host in (exported, tried)
        if host
    )


@dataclass(frozen=True)
class _Files:
    """The env files read, each once, as a pipe gives its content once, and
    before the instance is chosen: a trusted one may list the instances."""

    reads: list[tuple[Path, dict[str, str | None], str]]  # values and text
    trusted: dict[str, str | None]  # what the trusted one gives
    trusted_read: bool
    project_file: Path | None
    refused: Path | None
    named: bool  # `QBIT_OPS_ENV_FILE` chose the file


def _read_files() -> _Files:
    explicit_env_file = os.environ.get(APP_ENV_FILE_VARIABLE)
    if explicit_env_file:
        # As `load_dotenv(override=False)` reads it: the shell wins in
        # interpolation, and `PYTHON_DOTENV_DISABLED` turns it off.
        env_file = _named_path(explicit_env_file)
        values, text = (
            ({}, "")
            if _dotenv_off()
            else _read_env_file(env_file, override=False)
        )
        _refuse_unread_list(env_file, text)
        there = _file_mode(env_file) != 0
        return _Files(
            [(env_file, values, text)], values, there, None, None, True
        )
    reads: list[tuple[Path, dict[str, str | None], str]] = []
    trusted: dict[str, str | None] = {}
    trusted_read = False
    project_file = refused = None
    user_env_file = get_user_env_file()
    for env_file in _default_files_to_read():
        with _readable(env_file):
            present = stat.S_ISREG(_file_mode(env_file))
        if not present:
            continue
        if env_file == user_env_file:
            trusted_read = True
            values, text = _read_env_file(env_file)
            _refuse_unread_list(env_file, text)
            trusted = values
        else:
            project_file = env_file
            values, text = _read_project_env(env_file)
            command = values.pop(PASSWORD_COMMAND_VARIABLE, None)
            if (command or "").strip():
                refused = env_file
        reads.append((env_file, values, text))
    return _Files(reads, trusted, trusted_read, project_file, refused, False)


@_one_pass()
def _resolve(tried: str = "", *, renamed: bool = False) -> _Resolution:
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
    rules files out in the same way, except the trusted file of a list of
    instances, `renamed` making one: saving one of them keeps its other
    lines whatever the address.

    Only the variables of one instance are taken, the selected one
    (`select_instance`) else the default one, and every rule above holds
    for them: `QBIT_HOST` stands for its host variable. The settings of the
    others are neither taken nor exported.
    """
    added: dict[str, str] = {}
    origin: dict[str, Path] = {}
    ignored: list[str] = []
    withheld: Path | None = None
    left_out: list[tuple[Path, tuple[str, ...], InstanceVariables]] = []
    key_file: Path | None = None  # the file whose key this leaves out

    files = _read_files()
    project_file = files.project_file
    listing = _listing(files.trusted)
    name, names = _chosen(listing)
    several = names.host != HOST_VARIABLE or bool(declared_instances(listing))
    listed = renamed or several
    # A key from a file never wins over a login the shell provides: the
    # shell outranks every file.
    shell_login = [
        variable
        for variable in (names.user, names.password, names.password_command)
        if _exported(variable).strip()
    ]

    def of_another_instance(variable: str) -> bool:
        """A connection setting the instance read does not take."""
        key = _environment_name(variable)
        return key not in names.settings and (
            key in _CONNECTION_NAMES or (several and is_instance_variable(key))
        )

    def take(
        env_file: Path,
        values: dict[str, str | None],
        connection: bool,
        elsewhere: bool,
    ):
        nonlocal withheld, key_file
        if elsewhere:
            unused = tuple(
                variable
                for variable, value in values.items()
                if (value or "").strip()
                and not _settled_by_the_shell(variable)
                and _environment_name(variable) not in _FILE_CHOOSERS
                and not of_another_instance(variable)
            )
            if connection and any(v in names.every for v in unused):
                withheld = env_file
            left_out.append((env_file, unused, names))
            return
        for variable, value in values.items():
            if (
                value is None
                or _settled_by_the_shell(variable)
                or variable in added
                or _environment_name(variable) in _FILE_CHOOSERS
                or of_another_instance(variable)
                or (variable in names.every and not connection)
            ):
                continue
            if variable == names.api_key and shell_login:
                # Half a login is no credential of its own: say what it cost.
                whole = names.user in shell_login and len(shell_login) > 1
                if not whole and value.strip():
                    key_file = env_file
                continue
            added[variable], origin[variable] = value, env_file

    claimed = False
    shell_provides_connection = any(
        _exported(variable).strip() for variable in names.every
    )
    for env_file, values, text in files.reads:
        # Before the project file's connection names are dropped, the host
        # with them.
        ruling = "" if listed and env_file != project_file else tried
        elsewhere = _leaves_aside(values, text, ruling, names.host)
        if (
            env_file == project_file
            and shell_provides_connection
            and names.host == HOST_VARIABLE
        ):
            # A line without `=` carries nothing; `QBIT_USER=` does.
            ignored += [
                variable
                for variable in CONNECTION_VARIABLES
                if values.pop(variable, None) is not None
            ]
        claims = not claimed and any(
            (values.get(variable) or "").strip() for variable in names.every
        )
        claimed = claimed or claims
        take(env_file, values, claims or files.named, elsewhere)
    supplied = [variable for variable in names.every if variable in added]
    return _Resolution(
        added=added,
        origin=origin,
        source=next((origin[n] for n in supplied if added[n].strip()), None),
        trusted_read=files.trusted_read,
        project_file=project_file,
        project_names=tuple(n for n in supplied if origin[n] == project_file),
        ignored=tuple(ignored),
        withheld=withheld,
        left_out=tuple(left_out),
        refused=files.refused,
        key_note=(
            ""
            if key_file is None
            else f"{names.api_key} of {key_file} is not used: the "
            f"environment provides {shell_login[0]}, and what the shell sets "
            f"wins over a file. Unset {shell_login[0]} to use the key."
        ),
        name=name,
        names=names,
        listed=listed,
    )


def _dotenv_off() -> bool:
    return os.environ.get("PYTHON_DOTENV_DISABLED", "").casefold() in (
        _DOTENV_OFF
    )


def _environment_name(name: str) -> str:
    """`name` as `os.environ` holds it: in upper case under Windows, where
    the spellings of one name are one variable."""
    return os.environ.decodekey(os.environ.encodekey(name))


def _set_by_the_shell(name: str) -> bool:
    """Whether `os.environ` holds `name` other than as a file put it there."""
    given = _from_files.get(_environment_name(name))
    return name in os.environ and os.environ[name] != given


def _settled_by_the_shell(name: str) -> bool:
    """Whether the shell sets `name`, or another spelling of a TLS or proxy
    setting: `http_proxy` in a file does not win over `HTTP_PROXY`."""

    def spelled(name: str) -> str:
        return name.upper().removeprefix("PYTHON_")

    return _set_by_the_shell(name) or any(
        spelled(other) == spelled(name) and _set_by_the_shell(other)
        for other in _SHARED_SETTINGS
    )


def _exported(name: str) -> str:
    """What the shell gives `name`, "" for nothing or for a file's value."""
    return os.environ[name] if _set_by_the_shell(name) else ""


def _connection_values(resolution: _Resolution) -> dict[str, str]:
    """The settings of the instance read, once every name and value a file
    gives has been found to be one an environment takes."""
    for name, value in resolution.added.items():
        origin = resolution.origin[name]
        if "=" in name or "\0" in name:
            raise ConfigError(f"A variable name in {origin} cannot be set.")
        if "\0" in value:
            # An unknown name may be part of a secret split over two lines.
            known = name in _SHOWN_NAMES or name in resolution.names.settings
            shown = name if known else "A variable"
            raise ConfigError(f"{shown} in {origin} holds a NUL byte.")
    kept = resolution.names.settings
    values = {
        name: os.environ[name] for name in kept if _set_by_the_shell(name)
    }
    values.update(
        (name, value)
        for name, value in resolution.added.items()
        if name in kept
    )
    return values


def _beside_the_connection(
    resolution: _Resolution,
) -> dict[str, tuple[str, str]]:
    """What the files give beside the connection (a proxy, a certificate
    bundle...): the name and value, by the name the environment gives each;
    the first spelling of one wins."""
    given: dict[str, tuple[str, str]] = {}
    for name, value in resolution.added.items():
        key = _environment_name(name)
        if key not in resolution.names.settings:
            given.setdefault(key, (name, value))
    return given


def _network(resolution: _Resolution) -> dict[str, str | None]:
    """The TLS and proxy settings of the instance read: the shell's, then
    those its files give."""
    given = _beside_the_connection(resolution)
    network: dict[str, str | None] = {}
    for name in _SHARED_SETTINGS:
        key = _environment_name(name)
        if _set_by_the_shell(name):
            network[name] = os.environ[name]
        else:
            network[name] = given[key][1] if key in given else None
    return network


@_one_pass()
def _load_env_files(resolution: _Resolution | None = None) -> dict[str, str]:
    """Resolve the configuration; return what `_connection_values` returns.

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
    given = _beside_the_connection(resolution)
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
    _files_host = normalize_value(values.get(resolution.names.host, ""))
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
def settings_for_a_try(
    host: str, instance: str | None = None, *, renamed: bool = False
) -> Iterator[None]:
    """While `host` is tried, the settings the files give it at that moment,
    read as `instance` when one is named,
    `without_settings_of_another_instance`; then those of the instance in
    use again, and the records of its load with them. A file whose other
    lines `keep_other_lines` would not keep for `host` gives none. `renamed`
    says the save gives that instance another name.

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
        reading = (
            reading_instance(instance, new=True) if instance else nullcontext()
        )
        with suppress(ConfigError, OSError), reading:
            if not (named and _named_path(named).is_fifo()):
                resolution = _resolve()
                files_name = _connection_values(resolution).get(
                    resolution.names.host, ""
                )
                # Under an exported host, a file for another one is left out;
                # a folder's `.env` could set no proxy or certificate anyway.
                another = (
                    any(
                        path != resolution.project_file
                        for path, _, _ in resolution.left_out
                    )
                    or not resolution.trusted_read
                    or _instance(files_name) != _instance(host)
                )
                if not (another and _instance(host) == _instance(records[0])):
                    tried = _resolve(host, renamed=renamed)
                    _load_env_files(tried)
                    if tried.listed:
                        # The save keeps these settings for this host.
                        _files_host = host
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


def _instance_read(
    values: dict[str, str | None], text: str
) -> tuple[InstanceVariables, bool]:
    """The variables of the instance a file with `values` is read as, and
    whether it holds several. Raises when its list cannot be read, or a
    line of `text` that would give it."""
    if line := _unread_list_line(text):
        raise ConfigError(
            f"Line {line}, which says which instances there are, cannot be "
            "read."
        )
    listing = _listing(values)
    _, names = _chosen(listing)
    several = names.host != HOST_VARIABLE or bool(declared_instances(listing))
    return names, several


def check_instance_list(path: Path, text: str, host: str | None = None) -> None:
    """Raise `ConfigError` when `keep_other_lines` would leave `text`, the
    content of `path`, as it is: the instances it lists cannot be read, or
    saving a connection to `host` would change what another line reads."""
    bindings = parse_stream(StringIO(text))
    values = _resolved(
        ((b.key, b.value) for b in bindings if b.key is not None), True
    )
    try:
        names, several = _instance_read(values, text)
    except (ConfigError, InvalidInputError) as error:
        raise ConfigError(f"{error} Fix {path} first.") from None
    if several:
        _refuse_shared_references(text, values, names, host)


@dataclass(frozen=True)
class IgnoredLine:
    """A setting an env file writes and the instance read does not take."""

    variable: str
    file: Path
    reason: str


# A setting's name at the start of a line `python-dotenv` cannot read.
_UNREAD_SETTING = re.compile(r"(?:export[ \t]+)?'?([A-Za-z_]\w*)(?![\w.-])")


@_one_pass()
def describe_ignored_lines() -> tuple[IgnoredLine, ...]:
    """The settings the env files write and the instance read does not take,
    each with why, and never with its value.

    A line of another listed instance is read with that instance, so it is
    not one. Only the names this package reads are spelled out: what reads as
    a name in a badly written file can be half of a secret.
    """
    # A pipe gives its content once, to the command that connects.
    if _trusted_is_pipe():
        return ()
    resolution = _resolve()
    files = _read_files()
    listing = _listing(files.trusted)
    of_listed = {
        variable
        for name in declared_instances(listing) or (DEFAULT_INSTANCE_NAME,)
        for variable in instance_variables(name, listing).settings
    }
    superseded = _superseded_credentials(resolution)
    found: dict[tuple[str, Path], str] = {}
    for env_file, _, text in files.reads:
        for binding in parse_stream(StringIO(text)):
            if binding.error:
                start = _UNREAD_SETTING.match(binding.original.string.lstrip())
                written = start[1] if start else None
            else:
                written = binding.key if (binding.value or "").strip() else None
            if written is None:
                continue
            name = _environment_name(written)
            if not (
                name in _SHOWN_NAMES
                or name == APP_ENV_FILE_VARIABLE
                or is_instance_variable(name)
            ):
                continue
            reason = (
                "its line cannot be read"
                if binding.error
                else _why_ignored(
                    name,
                    env_file,
                    resolution,
                    in_project=env_file == files.project_file,
                    of_listed=of_listed,
                )
                or superseded.get(name)
            )
            if reason:
                found[name, env_file] = reason
    return tuple(
        IgnoredLine(name, env_file, reason)
        for (name, env_file), reason in found.items()
    )


def _superseded_credentials(resolution: _Resolution) -> dict[str, str]:
    """The credential variables of the instance read that another one
    replaces, each with why."""
    values = _connection_values(resolution)
    names = resolution.names
    unused: tuple[str, ...]
    if normalize_value(values.get(names.api_key, "")):
        used = names.api_key
        unused = (names.user, names.password, names.password_command)
    elif _password_command(resolution, values):
        used, unused = names.password_command, (names.password,)
    else:
        used, unused = names.password, (names.password_command,)
    return dict.fromkeys(unused, f"{used} is used instead")


def _why_ignored(
    name: str,
    env_file: Path,
    resolution: _Resolution,
    *,
    in_project: bool,
    of_listed: set[str],
) -> str | None:
    """Why the line of `env_file` setting `name` is not read, `None` when it
    is."""
    names = resolution.names
    if name == APP_ENV_FILE_VARIABLE:
        return "no file may choose which file is read"
    if _settled_by_the_shell(name):
        return "the shell sets it, and what the shell sets wins over a file"
    if any(
        env_file == left and name in unused
        for left, unused, _ in resolution.left_out
    ):
        return f"the file's {names.host} does not name the exported instance"
    if in_project and name == PASSWORD_COMMAND_VARIABLE:
        return "no command is run from the .env of the current directory"
    if in_project and name not in PROJECT_ENV_VARIABLES:
        return "the .env of the current directory cannot set it"
    if name in (INSTANCES_VARIABLE, DEFAULT_INSTANCE_VARIABLE):
        return None
    # Before the origin: with one instance, a file also exports the settings
    # of an instance nobody reads.
    if name not in names.settings and (
        name in _CONNECTION_NAMES or is_instance_variable(name)
    ):
        if name in of_listed and not in_project:
            return None
        return f"the instance read, {resolution.name}, reads {names.host}"
    if resolution.origin.get(name) == env_file:
        return None
    if name in names.every:
        if name == names.api_key and any(
            _exported(variable).strip()
            for variable in (names.user, names.password, names.password_command)
        ):
            return "the shell provides a login, which wins over a key"
        if in_project and name in resolution.ignored:
            return "the shell provides a connection setting"
        other = next(
            (
                resolution.origin[variable]
                for variable in names.every
                if variable in resolution.origin
            ),
            env_file,
        )
        if other != env_file:
            return f"the connection is read from {other}"
    first = resolution.origin.get(name)
    return f"{first} sets it first" if first else None


@_one_pass()
def check_env_file_replaceable(path: Path) -> None:
    """Raise, before anything is asked or sent, what saving a connection over
    `path` would refuse: `OSError` for a file it cannot keep, `ConfigError`
    for a text it does not save over."""
    text, _ = read_env_file_to_replace(path)
    if text:
        check_env_text_replaceable(path, text)


def check_env_text_replaceable(
    path: Path, text: str, host: str | None = None
) -> None:
    """Raise `ConfigError` for a `text` of `path` that `init` does not save
    over: one `check_instance_list` refuses, or a file the shell names with a
    line that cannot be read, which may well not be a settings file."""
    check_instance_list(path, text, host)
    if os.environ.get(APP_ENV_FILE_VARIABLE):
        _refuse_unread_line(path, parse_stream(StringIO(text)))


def _command_removed(
    text: str,
    values: dict[str, str | None],
    names: InstanceVariables,
    host: str,
) -> bool:
    """Whether saving a connection to `host` drops the password command of
    `names`: nothing ties it to `host`, and its password would be sent
    there."""
    unread = _has_unread_host_line(text, names.host)
    return names.host not in values or _for_another_instance(
        values, unread, host, names.host
    )


def _refuse_shared_references(
    text: str,
    values: dict[str, str | None],
    names: InstanceVariables,
    host: str | None,
) -> None:
    """Refuse to save the connection of `names`, one instance of several, when
    a line of another reads a setting the save changes. `host` is `None`
    before it is asked, and then the removal of the password command is
    left out."""
    touched = set(names.connection)
    command = names.password_command
    # A command that reads one of these settings changes with them.
    reads_them = any(
        binding.key is not None
        and _environment_name(binding.key) == command
        and _takes_from(binding.value or "", touched)
        for binding in parse_stream(StringIO(text))
    )
    if reads_them or (
        host is not None
        and command in values
        and _command_removed(text, values, names, host)
    ):
        touched.add(command)
    _refuse_references(text, touched, own=names.every)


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
    alone, and `warnings` is told how many lines go. A line `dotenv` cannot
    read is dropped, and so is the password command of a file that names no
    instance, which `warnings` is told.

    A file that holds several instances loses nothing else: only the
    connection lines of the instance read change, `_replace_instance`. Where
    another line reads one of them, `existing` is returned and `warnings`
    told.
    """
    bindings = list(parse_stream(StringIO(existing)))
    values = _resolved(
        ((b.key, b.value) for b in bindings if b.key is not None), True
    )
    try:
        names, several = _instance_read(values, existing)
        if several:
            _refuse_shared_references(existing, values, names, host)
    except (ConfigError, InvalidInputError) as error:
        if warnings is not None:
            warnings.append(f"Nothing was saved. {error}")
        return existing
    given = {binding.key for binding in parse_stream(StringIO(connection))}
    if (
        warnings is not None
        and (values.get(names.password) or "").strip()
        and not given & {PASSWORD_VARIABLE, API_KEY_VARIABLE}
    ):
        warnings.append(
            f"The {names.password} line was removed from the file: "
            f"{names.password_command} gives the password."
        )
    if several:
        return _replace_instance(
            host, existing, connection, values, names, warnings
        )
    if _for_another_instance(values, _has_unread_host_line(existing), host):
        removed = sum(
            bool(line.strip())
            for binding in bindings
            if binding.key not in CONNECTION_VARIABLES
            for line in binding.original.string.split("\n")
        )
        if removed and warnings is not None:
            lines = "line was" if removed == 1 else "lines were"
            warnings.append(
                f"{removed} other {lines} removed from the file: its "
                f"{HOST_VARIABLE} did not name this server."
            )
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


def _replace_instance(
    host: str,
    existing: str,
    connection: str,
    values: dict[str, str | None],
    names: InstanceVariables,
    warnings: list[str] | None,
) -> str:
    """`existing` with the connection lines of the instance `names` reads
    replaced by those of `connection`; every other line stays, one `dotenv`
    cannot read with them."""
    keys = dict(zip(CONNECTION_VARIABLES, names.connection, strict=True))
    block = "".join(
        b.original.string.replace(b.key, keys.get(b.key, b.key), 1)
        for b in parse_stream(StringIO(connection))
        if b.key is not None
    )
    replaced = names.connection
    if _command_removed(existing, values, names, host):
        replaced += (names.password_command,)
        if warnings is not None and names.password_command in values:
            warnings.append(
                f"The {names.password_command} line was removed from the "
                f"file: its {names.host} did not name this server."
            )
    parts: list[str] = []
    at = None  # where the new lines go
    broken = False  # an unread line above could swallow what follows it
    for binding in parse_stream(StringIO(existing)):
        text = binding.original.string
        if binding.key in replaced:
            parts.append(text[: len(text) - len(text.lstrip())])
            if at is None and not broken:
                at = len(parts)
        else:
            broken = broken or binding.error
            parts.append(text)
    if at is None:
        at = 0 if broken else len(parts)
    before = "".join(parts[:at])
    if before and not before.endswith("\n"):
        before += "\n"
    return before + block + "".join(parts[at:])


def _read_env_file(
    env_file: Path, *, interpolate: bool = True, override: bool = True
) -> tuple[dict[str, str | None], str]:
    """The values of `env_file` and its text. Read once, as a pipe gives it
    once."""
    with _readable(env_file):
        text = _file_text(env_file)
    written = DotEnv(None, stream=StringIO(text), interpolate=False).parse()
    values = _resolved(written, override) if interpolate else dict(written)
    return values, text


def _has_unread_host_line(text: str, variable: str = HOST_VARIABLE) -> bool:
    """Whether a line of `text` starts as a `variable` one without having
    been read as one: an open quote, stray text, or a quote opened above
    it."""
    return any(
        binding.key != variable
        and _names_the_host(binding.original.string, variable)
        for binding in parse_stream(StringIO(text))
    )


@lru_cache
def _host_patterns(variable: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """What makes a line one of `variable`, a host one, comments aside and
    in any case, whatever comes before the name (`set`, `$env:`, an
    invisible character): the name before any `=`, or an `=` or `:` right
    after it. A `${NAME}` reference, its default included, assigns nothing.
    The second pattern is for the continuation lines of a quoted value,
    which may quote the name in passing: only an assignment there counts.
    """
    assigned = rf"""[^#\n]*(?<!\w)(?<!\$\{{){variable}["'`\s]*[=:]"""
    return (
        re.compile(
            rf"[^#=\n]*(?<!\w){variable}(?![\w.-])|{assigned}", re.IGNORECASE
        ),
        re.compile(rf"^{assigned}", re.MULTILINE | re.IGNORECASE),
    )


def _names_the_host(lines: str, variable: str) -> bool:
    """Whether what `dotenv` read as one binding holds a `variable` line."""
    line, continued = _host_patterns(variable)
    first, _, continuation = lines.lstrip().partition("\n")
    return bool(line.match(first) or continued.search(continuation))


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


def _trusted_is_pipe() -> bool:
    """Whether the trusted env file is a pipe. One that cannot even be looked
    at raises `ConfigError`, as one that cannot be read."""
    env_file = trusted_env_file()
    with _readable(env_file):
        return stat.S_ISFIFO(_file_mode(env_file))


def _file_text(env_file: Path) -> str:
    """The text of `env_file`; a path that is neither a file nor a pipe
    holds nothing, as `dotenv` has it."""
    mode = _file_mode(env_file)
    if not (stat.S_ISREG(mode) or stat.S_ISFIFO(mode)):
        return ""
    return env_file.read_text(encoding="utf-8")


def _read_project_env(env_file: Path) -> tuple[dict[str, str | None], str]:
    """`_read_env_file`, cut to what a working-directory `.env` may set.

    A working-directory `.env` belongs to whatever project the shell
    happens to be in. It may only set qbit-ops variables: `HTTP_PROXY`,
    `REQUESTS_CA_BUNDLE` or the certificate opt-out would otherwise steer
    where the login is sent. `${NAME}` in it would splice the shell's own
    variables into a value this process then sends credentials to, so it
    stays literal. Loading, `doctor` and `init` all read it through here.
    """
    values, text = _read_env_file(env_file, interpolate=False)
    return {
        variable: value
        for variable, value in values.items()
        # The password command comes through to be refused.
        if variable in _PROJECT_READ
    }, text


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
        host = HOST_VARIABLE
        for env_file, left_out, instance in _left_out:
            shown = _SHOWN_NAMES | set(instance.settings)
            listed = ", ".join(n for n in left_out if n in shown)
            others = sum(n not in shown for n in left_out)
            if others:
                counted = f"{others} other{'s' if others > 1 else ''}"
                listed = f"{listed} and {counted}" if listed else counted
            if listed:
                host = instance.host
                parts.append(f"{listed} in {env_file}")
        _left_out_reported = bool(parts)
        if parts:
            sentences.append(
                f"Not used, the file's {host} not naming the "
                f"exported instance: {'; '.join(parts)}. Export what this "
                "instance needs, fix or remove that line, or unset "
                f"{host}."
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
    select_instance(None)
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


@_one_pass()
def host_from_folder_file(name: str) -> bool:
    """Whether the host of the instance `name` is read in the `.env` of the
    current folder. A pipe is not read again: it gives its content once."""
    with suppress(ConfigError, OSError):
        if _trusted_is_pipe():
            return False
        folder = Path.cwd()
        with reading_instance(name):
            source = _resolve().source
        return source is not None and folder / source == folder / (
            PROJECT_ENV_FILE
        )
    return False


@_one_pass()
def instance_masking_sources(
    name: str, target: Path
) -> tuple[MaskingSource, ...]:
    """`collect_masking_sources` as the instance `name` reads."""
    with reading_instance(name):
        return collect_masking_sources(target)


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
        variables = resolution.names.connection
    except ConfigError:
        project_file, project_names, over_password = None, (), ()
        variables = CONNECTION_VARIABLES
    return over_password + detect_masking_sources(
        target,
        environment=os.environ,
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
        project_env_file=project_file,
        project_env_variables=project_names,
        variables=variables,
    )


def _command_over_saved_password(
    resolution: _Resolution, target: Path
) -> tuple[MaskingSource, ...]:
    """The password command that takes the place of what was just saved in
    `target`, a password or an API key, if one is set."""
    names = resolution.names
    values = _connection_values(resolution)
    if normalize_value(values.get(names.api_key, "")):
        return ()
    if not _password_command(resolution, values):
        return ()
    origin = resolution.origin.get(names.password_command)
    if origin not in (None, target):
        return ()
    saved, _ = _read_env_file(target)
    kind = MaskingKind.PASSWORD_COMMAND
    if normalize_value(saved.get(names.api_key) or ""):
        kind = MaskingKind.PASSWORD_COMMAND_OVER_KEY
    elif not normalize_value(saved.get(names.password) or ""):
        return ()
    return (
        MaskingSource(
            kind=kind,
            variable=names.password_command,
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

"""Load qBittorrent connection settings from the environment."""

import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

from qbit_core.config import (
    CONNECTION_VARIABLES,
    HOST_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
)
from qbit_core.features.connection_setup import (
    MaskingSource,
    detect_masking_sources,
)

PROJECT_ENV_FILE = ".env"
SMALL_CAPS_TITLES_VARIABLE = "QBIT_OPS_SMALL_CAPS_TITLES"
APP_ENV_FILE_VARIABLE = "QBIT_OPS_ENV_FILE"
APP_CONFIG_DIR = "qbit-ops"
# The only names a working-directory `.env` may set. `QBIT_OPS_ENV_FILE` is
# left out on purpose: `_load_env_files` runs more than once per process,
# so a project file naming one would have it loaded unfiltered next time.
PROJECT_ENV_VARIABLES = (*CONNECTION_VARIABLES, SMALL_CAPS_TITLES_VARIABLE)

# What earlier `_load_env_files` passes of this process recorded about the
# working-directory `.env`: the connection values it put into `os.environ`
# (so a later pass does not take them for the shell's), and the names it
# left unread because the shell already provided some.
_taken_from_project: dict[str, str] = {}
_ignored_from_project: set[str] = set()
_ignored_reported = False

__all__ = [
    "QbitConfig",
    "ConfigError",
    "load_qbit_config",
    "get_user_env_file",
    "get_active_env_file_path",
    "collect_masking_sources",
    "describe_connection_config_source",
    "load_small_caps_titles_preference",
    "take_ignored_connection_variables",
]


class ConfigError(RuntimeError):
    """Report invalid or missing application configuration."""


def load_qbit_config() -> QbitConfig:
    """Load qBittorrent configuration from `.env` and environment variables."""
    _load_env_files()

    missing_variables: list[str] = []
    host = _read_required_env(HOST_VARIABLE, missing_variables)
    username = _read_required_env(USER_VARIABLE, missing_variables)
    password = _read_required_env(PASSWORD_VARIABLE, missing_variables)

    if missing_variables:
        variables = ", ".join(missing_variables)
        raise ConfigError(
            "Missing required environment variable(s): "
            f"{variables}. Run 'qbit-ops init' to create "
            f"{get_user_env_file()}, or set them in the environment."
        )

    return QbitConfig(host=host, username=username, password=password)


def load_small_caps_titles_preference() -> bool:
    """Whether TUI window titles should use Unicode small capitals.

    A setting, not a probe: no process can read the terminal's font, so
    the only honest switch is one the operator throws. Off by default --
    the letter-spaced capitals need no glyph a font might be missing,
    and `qbit-ops doctor` explains what opting in requires.
    """
    _load_env_files()
    value = os.getenv(SMALL_CAPS_TITLES_VARIABLE, "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _load_env_files() -> None:
    """Load env files without overriding existing environment values.

    Only the user file and `QBIT_OPS_ENV_FILE` (set by the shell) may set
    any variable, and only the shell may set `QBIT_OPS_ENV_FILE`; the
    working-directory `.env` is cut to `PROJECT_ENV_VARIABLES`, is not
    interpolated, and is not read for the three connection variables once
    the environment provides any of them (see
    `take_ignored_connection_variables`).

    The three connection variables are claimed atomically by the first
    default file that defines any of them; a later file never fills in
    the rest. Composing them key-by-key would let an incidental `.env`
    in the working directory redefine QBIT_HOST alone and have the real
    QBIT_USER/QBIT_PASSWORD filled in from the trusted user file --
    silently redirecting real credentials to an attacker-chosen host.
    """
    explicit_env_file = os.getenv(APP_ENV_FILE_VARIABLE)
    if explicit_env_file:
        load_dotenv(
            dotenv_path=Path(explicit_env_file).expanduser(),
            override=False,
        )
        return

    connection_variables_claimed = False
    user_env_file = get_user_env_file()
    environment_provides_connection = _environment_provides_connection()
    for env_file in _get_default_env_files():
        if not env_file.is_file():
            continue
        is_project_file = env_file != user_env_file
        if is_project_file:
            values = _read_project_env(env_file)
            if environment_provides_connection:
                for variable in CONNECTION_VARIABLES:
                    # A line without `=` carries nothing; `QBIT_USER=` does.
                    if values.pop(variable, None) is not None:
                        _ignored_from_project.add(variable)
        else:
            values = dotenv_values(env_file)
            # Only the shell may name another env file (see above).
            values.pop(APP_ENV_FILE_VARIABLE, None)
        skip_connection_variables = connection_variables_claimed
        if not connection_variables_claimed and any(
            (values.get(variable) or "").strip()
            for variable in CONNECTION_VARIABLES
        ):
            connection_variables_claimed = True
        for variable, value in values.items():
            if value is None:
                continue
            if skip_connection_variables and variable in CONNECTION_VARIABLES:
                continue
            if is_project_file and variable in CONNECTION_VARIABLES:
                if variable not in os.environ:
                    _taken_from_project[variable] = value
            os.environ.setdefault(variable, value)


def _read_project_env(env_file: Path) -> dict[str, str | None]:
    """The values of the working-directory `.env` that may be used.

    A working-directory `.env` belongs to whatever project the shell
    happens to be in. It may only set qbit-ops variables: `HTTP_PROXY`,
    `REQUESTS_CA_BUNDLE` or the certificate opt-out would otherwise steer
    where the login is sent. `${NAME}` in it would splice the shell's own
    variables into a value this process then sends credentials to, so it
    stays literal. Loading, `doctor` and `init` all read it through here.
    """
    return {
        variable: value
        for variable, value in dotenv_values(
            env_file, interpolate=False
        ).items()
        if variable in PROJECT_ENV_VARIABLES
    }


def _environment_provides_connection() -> bool:
    """Whether the shell exported any connection variable.

    A value this process took from the project `.env` on an earlier pass
    sits in `os.environ` too, but the shell did not provide it.
    """
    return any(
        (os.environ.get(variable) or "").strip()
        and _taken_from_project.get(variable) != os.environ[variable]
        for variable in CONNECTION_VARIABLES
    )


def take_ignored_connection_variables() -> tuple[str, ...]:
    """Names of the connection variables the project `.env` carried and
    that were not read because the environment already provides some.

    Returns them once per process, then nothing, so a caller can warn
    without repeating itself across the several `_load_env_files` passes.
    """
    global _ignored_reported
    if _ignored_reported:
        return ()
    names = tuple(v for v in CONNECTION_VARIABLES if v in _ignored_from_project)
    _ignored_reported = bool(names)
    return names


def _forget_project_env_history() -> None:
    """Reset what earlier passes recorded; for tests."""
    global _ignored_reported
    _taken_from_project.clear()
    _ignored_from_project.clear()
    _ignored_reported = False


def _get_default_env_files() -> list[Path]:
    """Return default env files from local project and user config locations.

    Tests must isolate `HOME`/`XDG_CONFIG_HOME` and the working directory,
    or this can resolve a real `.env` and hit a live qBittorrent instance.
    """
    return [
        Path.cwd() / PROJECT_ENV_FILE,
        get_user_env_file(),
    ]


def get_user_env_file() -> Path:
    """Return the user-level qbit-ops env file path."""
    xdg_config_home = os.getenv("XDG_CONFIG_HOME")
    config_home = (
        Path(xdg_config_home).expanduser()
        if xdg_config_home
        else Path.home() / ".config"
    )

    return config_home / APP_CONFIG_DIR / PROJECT_ENV_FILE


def get_active_env_file_path() -> Path:
    """Return the `.env` location `_load_env_files()` would consult first.

    Mirrors its precedence -- explicit `QBIT_OPS_ENV_FILE`, else a
    project-local `.env`, else the user config file -- without requiring
    the file to exist or to define a connection variable, unlike
    `describe_connection_config_source()`. `qbit_ops.cli.completion_cache`
    anchors the completion cache next to this path, so pointing
    `QBIT_OPS_ENV_FILE` at a different instance also points completion
    at a different cache file.
    """
    explicit_env_file = os.getenv(APP_ENV_FILE_VARIABLE)
    if explicit_env_file:
        return Path(explicit_env_file).expanduser()

    project_env_file = Path.cwd() / PROJECT_ENV_FILE
    if project_env_file.is_file():
        return project_env_file

    return get_user_env_file()


def describe_connection_config_source() -> Path | None:
    """Name the file `load_qbit_config()` sources connection variables from.

    Read-only mirror of `_load_env_files`'s precedence -- an explicit
    `QBIT_OPS_ENV_FILE` if it exists and defines a connection variable,
    else the first default file that does. `None` means the values (if
    any) came from already-exported process variables, not a file.
    """
    explicit_env_file = os.getenv(APP_ENV_FILE_VARIABLE)
    if explicit_env_file:
        candidate = Path(explicit_env_file).expanduser()
        if candidate.is_file() and _defines_a_connection_variable(candidate):
            return candidate
        return None

    user_env_file = get_user_env_file()
    project_is_read = not _environment_provides_connection()
    for env_file in _get_default_env_files():
        is_project_file = env_file != user_env_file
        if is_project_file and not project_is_read:
            continue
        if env_file.is_file() and _defines_a_connection_variable(
            env_file, is_project_file=is_project_file
        ):
            return env_file

    return None


def _defines_a_connection_variable(
    env_file: Path, *, is_project_file: bool = False
) -> bool:
    values = (
        _read_project_env(env_file)
        if is_project_file
        else dotenv_values(env_file)
    )
    return any(
        (values.get(variable) or "").strip()
        for variable in CONNECTION_VARIABLES
    )


def collect_masking_sources(target: Path) -> tuple[MaskingSource, ...]:
    """Report which live configuration sources outrank `target`.

    The observation half of the precedence contract: reads the process
    environment and the current directory's `.env` (the two sources
    `_load_env_files` resolves before the user file), then hands the
    facts to `detect_masking_sources` for classification. A snapshot,
    not a prediction -- a shell opened later with different exports is
    not covered.
    """
    project_env_file: Path | None = None
    project_env_variables: tuple[str, ...] = ()

    if (
        not (os.getenv(APP_ENV_FILE_VARIABLE) or "").strip()
        and not _environment_provides_connection()
    ):
        candidate = Path.cwd() / PROJECT_ENV_FILE
        if candidate.is_file():
            values = _read_project_env(candidate)
            project_env_file = candidate
            project_env_variables = tuple(
                variable
                for variable in CONNECTION_VARIABLES
                if (values.get(variable) or "").strip()
            )

    return detect_masking_sources(
        target,
        environment=os.environ,
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
        project_env_file=project_env_file,
        project_env_variables=project_env_variables,
    )


def _read_required_env(name: str, missing_variables: list[str]) -> str:
    """Read an environment variable and track missing values."""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        missing_variables.append(name)
        return ""

    return value.strip()

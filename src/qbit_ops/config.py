"""Load qBittorrent connection settings from the environment."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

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

# What the last `_load_env_files` pass put into `os.environ` (name -> value),
# so the next pass can tell it from what the shell exported; the connection
# names of the working-directory `.env` it left unread because the shell
# provides some; whether `take_ignored_connection_variables` said so already.
_applied: dict[str, str] = {}
_ignored_from_project: tuple[str, ...] = ()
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


@dataclass(frozen=True)
class _Resolution:
    """What the shell and the env files add up to."""

    shell: dict[str, str]  # the environment, minus what a file put there
    added: dict[str, str]  # what the files add to it
    source: Path | None  # the file that supplied a connection value
    project_file: Path | None  # the `.env` of the current directory
    project_names: tuple[str, ...]  # connection names it supplied
    ignored: tuple[str, ...]  # connection names it carried, left unread


def _resolve() -> _Resolution:
    """Resolve the configuration; loading, `doctor` and `init` read this.

    The starting point is the environment as the shell left it: what an
    earlier pass put there is taken out, so every pass gives what a fresh
    process would, whatever changed in between. `os.environ` is not touched.

    Only the user file and `QBIT_OPS_ENV_FILE` (set by the shell) may set
    any variable, and only the shell may set `QBIT_OPS_ENV_FILE`; the
    working-directory `.env` is cut to `PROJECT_ENV_VARIABLES`, is not
    interpolated, and is not read for the three connection variables once
    the shell provides any of them (see `take_ignored_connection_variables`).

    The three connection variables are claimed atomically by the first
    default file with a non-empty value for any of them; a later file never
    fills in the rest, and a file with only empty ones takes nothing.
    Composing them key-by-key would let an incidental `.env` in the working
    directory redefine QBIT_HOST alone and have the real QBIT_USER and
    QBIT_PASSWORD filled in from the trusted user file -- silently
    redirecting real credentials to another host.
    """
    shell = {k: v for k, v in os.environ.items() if _applied.get(k) != v}
    added: dict[str, str] = {}
    origin: dict[str, Path] = {}
    project_file: Path | None = None
    ignored: list[str] = []
    explicit_env_file = shell.get(APP_ENV_FILE_VARIABLE)
    if explicit_env_file:
        env_file = Path(explicit_env_file).expanduser()
        for name, value in dotenv_values(env_file).items():
            if value is not None and name not in shell:
                added[name], origin[name] = value, env_file
    else:
        claimed = False
        user_env_file = get_user_env_file()
        shell_provides_connection = any(
            (shell.get(name) or "").strip() for name in CONNECTION_VARIABLES
        )
        for env_file in _get_default_env_files():
            if not env_file.is_file():
                continue
            if env_file == user_env_file:
                values = dotenv_values(env_file)
                # Only the shell may name another env file (see above).
                values.pop(APP_ENV_FILE_VARIABLE, None)
            else:
                project_file = env_file
                values = _read_project_env(env_file)
                if shell_provides_connection:
                    # A line without `=` carries nothing; `QBIT_USER=` does.
                    ignored += [
                        name
                        for name in CONNECTION_VARIABLES
                        if values.pop(name, None) is not None
                    ]
            claims = not claimed and any(
                (values.get(name) or "").strip()
                for name in CONNECTION_VARIABLES
            )
            claimed = claimed or claims
            for name, value in values.items():
                if value is None or name in shell or name in added:
                    continue
                if name in CONNECTION_VARIABLES and not claims:
                    continue
                added[name], origin[name] = value, env_file
    supplied = [name for name in CONNECTION_VARIABLES if name in added]
    return _Resolution(
        shell=shell,
        added=added,
        source=next((origin[n] for n in supplied if added[n].strip()), None),
        project_file=project_file,
        project_names=tuple(n for n in supplied if origin[n] == project_file),
        ignored=tuple(ignored),
    )


def _load_env_files() -> None:
    """Resolve the configuration and bring `os.environ` to it.

    Only the differences are written, so a variable a thread reads while
    this runs is never missing; a variable the shell set is never touched.
    """
    global _applied, _ignored_from_project
    resolution = _resolve()
    for name, value in resolution.added.items():
        if os.environ.get(name) != value:
            os.environ[name] = value
    for name, value in _applied.items():
        if name not in resolution.added and os.environ.get(name) == value:
            del os.environ[name]
    _applied = dict(resolution.added)
    _ignored_from_project = resolution.ignored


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


def _forget_project_env_history() -> None:
    """Reset what earlier passes recorded; for tests."""
    global _applied, _ignored_from_project, _ignored_reported
    _applied = {}
    _ignored_from_project = ()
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
    """Name the file that supplied a connection value `load_qbit_config()`
    uses: the first of the files `_resolve` reads that did.

    `None` means no file did: the values (if any) all came from the
    shell, even when a complete file exists.
    """
    return _resolve().source


def collect_masking_sources(target: Path) -> tuple[MaskingSource, ...]:
    """Report which live configuration sources outrank `target`.

    What `_resolve` finds in the shell and in the current directory's
    `.env` is handed to `detect_masking_sources` for classification. A
    snapshot, not a prediction -- a shell opened later with different
    exports is not covered.
    """
    resolution = _resolve()
    return detect_masking_sources(
        target,
        environment=resolution.shell,
        explicit_env_file_variable=APP_ENV_FILE_VARIABLE,
        project_env_file=resolution.project_file,
        project_env_variables=resolution.project_names,
    )


def _read_required_env(name: str, missing_variables: list[str]) -> str:
    """Read an environment variable and track missing values."""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        missing_variables.append(name)
        return ""

    return value.strip()

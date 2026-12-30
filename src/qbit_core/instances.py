"""Resolve one or several named qBittorrent instances from an environment.

Pure: the caller passes the mapping (typically `os.environ`); nothing
here reads the process environment or any file.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from qbit_core.config import (
    CONNECTION_VARIABLES,
    PASSWORD_COMMAND_VARIABLE,
    QbitConfig,
    normalize_value,
)
from qbit_core.errors import InvalidInputError

__all__ = [
    "DEFAULT_INSTANCE_NAME",
    "DEFAULT_INSTANCE_VARIABLE",
    "INSTANCES_VARIABLE",
    "InstanceVariables",
    "QbitInstance",
    "declared_instances",
    "default_instance",
    "instance_variables",
    "instances_from_environment",
    "is_instance_variable",
    "validate_instance_name",
]

INSTANCES_VARIABLE = "QBIT_INSTANCES"
DEFAULT_INSTANCE_VARIABLE = "QBIT_DEFAULT_INSTANCE"
DEFAULT_INSTANCE_NAME = "default"

_NAME_PATTERN = re.compile(r"[a-z0-9_-]{1,32}")
_NAME_RULE = (
    "use 1 to 32 characters among lowercase letters, digits, '-' and '_'."
)
_FIELDS = ("HOST", "USER", "PASSWORD", "API_KEY")
_INSTANCE_VARIABLE = re.compile(
    r"QBIT_(?:[A-Z0-9_]+_)?"
    r"(?:HOST|USER|PASSWORD|API_KEY|PASSWORD_COMMAND|PATH_MAP)"
)


@dataclass(frozen=True)
class QbitInstance:
    """A named qBittorrent connection."""

    name: str
    config: QbitConfig


@dataclass(frozen=True)
class InstanceVariables:
    """The variable names one instance is read from."""

    host: str
    user: str
    password: str
    api_key: str
    password_command: str
    path_map: str

    @property
    def connection(self) -> tuple[str, str, str, str]:
        """In the order of `qbit_core.config.CONNECTION_VARIABLES`."""
        return (self.host, self.user, self.password, self.api_key)

    @property
    def every(self) -> tuple[str, str, str, str, str]:
        """Those that make the connection."""
        return (*self.connection, self.password_command)

    @property
    def settings(self) -> tuple[str, str, str, str, str, str]:
        """Every variable of the instance, renamed and removed with it."""
        return (*self.every, self.path_map)


_UNPREFIXED = InstanceVariables(
    *CONNECTION_VARIABLES, PASSWORD_COMMAND_VARIABLE, "QBIT_PATH_MAP"
)


def _prefixed(name: str) -> InstanceVariables:
    return InstanceVariables(
        *(
            f"QBIT_{_env_token(name)}_{field}"
            for field in (*_FIELDS, "PASSWORD_COMMAND", "PATH_MAP")
        )
    )


def instance_variables(
    name: str, environ: Mapping[str, str | None]
) -> InstanceVariables:
    """The variables `name` is read from. `default` is `QBIT_HOST` and its
    neighbours, unless `environ` sets one of the `QBIT_DEFAULT_*` ones; any
    other name has its own prefix and never falls back."""
    if name != DEFAULT_INSTANCE_NAME:
        return _prefixed(name)
    if not (environ.get(INSTANCES_VARIABLE) or "").strip():
        return _UNPREFIXED
    own = _prefixed(name)
    if any((environ.get(variable) or "").strip() for variable in own.every):
        return own
    return _UNPREFIXED


def is_instance_variable(variable: str) -> bool:
    """Whether `variable` belongs to the connection of one instance, or says
    which instances there are."""
    return variable in (INSTANCES_VARIABLE, DEFAULT_INSTANCE_VARIABLE) or (
        _INSTANCE_VARIABLE.fullmatch(variable) is not None
    )


def declared_instances(
    environ: Mapping[str, str | None],
) -> tuple[str, ...]:
    """The names `QBIT_INSTANCES` lists, in order; none when it is blank or
    absent. Raises `InvalidInputError` for a bad or duplicate name, telling
    its position only: a badly written line can put a secret in the list."""
    declared = environ.get(INSTANCES_VARIABLE) or ""
    if declared.strip() == "":
        return ()
    names = [part.strip() for part in declared.split(",")]
    for position, name in enumerate(names, start=1):
        if _NAME_PATTERN.fullmatch(name) is None:
            raise InvalidInputError(
                f"Invalid instance name: {INSTANCES_VARIABLE}, entry "
                f"{position}; {_NAME_RULE}"
            )
    _reject_duplicates(names)
    return tuple(names)


def default_instance(environ: Mapping[str, str | None]) -> str:
    """The instance used when none is named: `QBIT_DEFAULT_INSTANCE`, else
    the first one listed, else `default`. Raises `InvalidInputError` for a
    default that is not listed."""
    names = declared_instances(environ) or (DEFAULT_INSTANCE_NAME,)
    chosen = (environ.get(DEFAULT_INSTANCE_VARIABLE) or "").strip()
    if not chosen:
        return names[0]
    if chosen not in names:
        raise InvalidInputError(
            f"{DEFAULT_INSTANCE_VARIABLE} names no listed instance; the "
            f"instances are: {', '.join(names)}."
        )
    return chosen


def validate_instance_name(name: str) -> str:
    """Return `name` when it is 1 to 32 of `a-z 0-9 - _`, else raise."""
    if _NAME_PATTERN.fullmatch(name) is None:
        raise InvalidInputError(f"Invalid instance name {name!r}: {_NAME_RULE}")
    return name


def instances_from_environment(
    environ: Mapping[str, str],
) -> tuple[QbitInstance, ...]:
    """Build the instances declared by `QBIT_INSTANCES`, in order.

    `QBIT_INSTANCES="main,second"` reads `QBIT_MAIN_HOST/USER/PASSWORD`
    and `QBIT_SECOND_*` (name uppercased, `-` becomes `_`). A blank or
    absent `QBIT_INSTANCES` yields one `default` instance read from
    `QBIT_HOST/QBIT_USER/QBIT_PASSWORD`, which a listed `default` reads too
    (`instance_variables`). A non-blank `API_KEY` replaces
    `USER` and `PASSWORD`. A password command is not run here, so an
    instance that has only that one is missing its password. Raises
    `InvalidInputError` for a bad or duplicate name, told by its position,
    or a required variable missing or blank; messages name variables and
    never quote a value.
    """
    names = declared_instances(environ) or (DEFAULT_INSTANCE_NAME,)
    return tuple(
        _build_instance(
            name, instance_variables(name, environ).connection, environ
        )
        for name in names
    )


def _env_token(name: str) -> str:
    return name.upper().replace("-", "_")


def _reject_duplicates(names: list[str]) -> None:
    seen: dict[str, int] = {}
    for position, name in enumerate(names, start=1):
        first = seen.setdefault(_env_token(name), position)
        if first != position:
            clash = (
                "repeats"
                if names[first - 1] == name
                else "reads the same variables as"
            )
            raise InvalidInputError(
                f"{INSTANCES_VARIABLE}, entry {position} {clash} entry "
                f"{first}; names must be unique."
            )


def _build_instance(
    name: str, variables: tuple[str, ...], environ: Mapping[str, str]
) -> QbitInstance:
    values = {
        variable: normalize_value(environ.get(variable, ""))
        for variable in variables
    }
    host, username, password, api_key = values.values()
    missing = [
        variable
        for variable, value in list(values.items())[: 1 if api_key else 3]
        if not value
    ]
    if missing and api_key:
        raise InvalidInputError(
            f"Instance {name!r} is missing {', '.join(missing)}: set it to "
            "a non-blank value."
        )
    if missing:
        raise InvalidInputError(
            f"Instance {name!r} is missing {', '.join(missing)}: set each "
            f"to a non-blank value, or set {variables[3]} instead of the "
            "user and password."
        )
    if api_key:
        return QbitInstance(
            name=name, config=QbitConfig(host=host, api_key=api_key)
        )
    return QbitInstance(
        name=name,
        config=QbitConfig(host=host, username=username, password=password),
    )

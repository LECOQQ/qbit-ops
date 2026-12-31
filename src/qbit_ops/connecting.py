"""Try a connection typed in the TUI, then save it as `init` saves it.

What reads or writes the configuration for the canvas is here: nothing under
`tui/` opens a file. No function returns a secret, and no message quotes one.
"""

from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from qbit_core.config import HOST_VARIABLE, QbitConfig
from qbit_core.errors import (
    InvalidInputError,
    QbitAuthenticationError,
    QbitConnectionError,
)
from qbit_core.features.connection_setup import (
    ConnectionAttempt,
    EnvFileExistsError,
    build_connection_config,
    try_connection,
    write_connection_env_file,
)
from qbit_core.features.status import read_server_versions, redact_host
from qbit_core.qbit.address import AT_SIGN
from qbit_core.qbit.client import create_qbit_client, failure_text
from qbit_ops.config import (
    ConfigError,
    InstanceExistsError,
    WithheldCredentialsError,
    awaits_password_command,
    check_instance_list,
    check_instance_save,
    collect_masking_sources,
    contradicting_host_variable,
    forget_failed_password_commands,
    host_from_folder_file,
    instance_masking_sources,
    keep_other_lines,
    load_instance_config,
    load_qbit_config,
    load_saved_instance,
    named_instance,
    plan_instance_rename,
    plan_instance_save,
    settings_for_a_try,
    trusted_env_file,
    unused_secret_reason,
    with_password,
    with_saved_command,
)

_ADDRESS = re.compile(r"https?://[^/\s]+")
_QUERY = re.compile(r"[?#]")
# The ":" of an address whose port is not a number.
_ODD_PORT = re.compile(r"\A@?(?:\[[^\]/]*\]|[^:/?#\[]*):(?!\d*(?:[/?#]|\Z))")
# What `failure_text` and the client say when nothing answered at all.
_UNANSWERED = ("No answer in time", "Unable to connect to qBittorrent")
# The whole of a try, however slowly it is answered.
TRY_SECONDS = 10.0
_LOOK_SECONDS = 0.05
# A version is shown on one line: a server cannot make it longer.
_VERSION_LENGTH = 32
_FOLDER_HOST = "This host comes from the .env in the current folder."


class Outcome(StrEnum):
    """How a try of a connection ended."""

    CONNECTED = "connected"
    REFUSED = "refused"
    UNANSWERED = "unanswered"
    FAILED = "failed"


@dataclass(frozen=True)
class Typed:
    """What a connection sheet holds when it is confirmed."""

    address: str = field(repr=False)
    user: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    api_key: str = field(default="", repr=False)
    with_key: bool = False
    #: The instance to save it as, `None` without a list of instances.
    name: str | None = None
    #: The instance being edited, `None` for one being added.
    previous: str | None = None


@dataclass(frozen=True)
class Tried:
    """A try, and the settings to write if it is to be saved."""

    outcome: Outcome
    config: QbitConfig
    why: str = ""
    version: str = ""
    #: The secret is the saved one: saving writes no connection line.
    kept: bool = False


@dataclass(frozen=True)
class Current:
    """What a sheet may show of a saved connection: no secret."""

    address: str = field(default="", repr=False)
    user: str = ""
    with_key: bool = False
    #: What to say of where these settings come from, or why they do not.
    note: str = ""


@dataclass(frozen=True)
class Saved:
    """A connection once written."""

    path: Path
    #: The address the commands will use, another source may outrank the file.
    host: str = field(repr=False)
    warnings: tuple[str, ...] = ()


def reads_as_address(text: str) -> bool:
    """Whether `text` says its scheme: nothing is guessed, and nothing is
    sent to an address the user did not write whole."""
    return _ADDRESS.match(text.strip()) is not None


def masked_address(text: str) -> str:
    """A typed address with bullets for whatever may open an account."""
    read = unicodedata.normalize("NFKC", text)
    scheme, cut, rest = read.partition("://")
    # Anything else before "://" may be the start of a password.
    if not cut or scheme.lower() not in ("http", "https"):
        scheme, cut, rest = "", "", read
    userinfo = ""
    signs = [sign.start() for sign in AT_SIGN.finditer(rest)]
    if signs:
        userinfo, rest = rest[: signs[-1]], rest[signs[-1] :]
        # No userinfo holds these: what stands around may all be secret.
        if any(mark in userinfo for mark in "/?#"):
            userinfo, rest = userinfo + rest, ""
    for opening in (_QUERY, _ODD_PORT):
        found = opening.search(rest)
        if found:
            rest = rest[: found.end()] + "•" * len(rest[found.end() :])
    return f"{scheme}{cut}{'•' * len(userinfo)}{rest}"


def shown_address(host: str) -> str:
    """An address without what may name or open an account."""
    shown = masked_address(redact_host(host))
    return shown.partition("://")[2].rstrip("/") or "…"


def _left_out_note(error: WithheldCredentialsError) -> str:
    """The cause and what to do about it, shorter than the commands say it."""
    secret = "API key is" if error.api_key else "user and password are"
    return (
        f"This shell sets {error.variable} for another instance than your "
        f"settings file, so its {secret} not used. Unset {error.variable} "
        "to go back to the file."
    )


def first_connection() -> Current:
    """What a first run knows before anything is typed: why the credentials
    of a file are left out, when they are."""
    try:
        # A pipe gives its content once, and the launch has read it.
        if not trusted_env_file().is_fifo():
            load_qbit_config(apply_settings=False)
    except WithheldCredentialsError as error:
        return Current(note=_left_out_note(error))
    except (ConfigError, InvalidInputError, OSError):
        pass
    return Current()


def current_connection(name: str) -> Current:
    """The saved settings of `name`, as far as they may be shown; empty when
    they cannot be read."""
    try:
        config = load_instance_config(name)
    except WithheldCredentialsError as error:
        return Current(note=_left_out_note(error))
    except (ConfigError, InvalidInputError, OSError):
        return Current()
    note = _FOLDER_HOST if host_from_folder_file(name) else ""
    return Current(config.host, config.username, bool(config.api_key), note)


def _build(typed: Typed, name: str) -> tuple[QbitConfig, bool]:
    """The settings to try as the instance `name`, and whether the saved
    secret is the one to use: that of an edit whose field was left empty,
    sent nowhere but where it was saved for, and written nowhere. A password
    command of the file also stands for an empty field."""
    secret = typed.api_key if typed.with_key else typed.password
    saved: QbitConfig | None = None
    if typed.previous is not None and not secret.strip():
        saved = load_instance_config(typed.previous)
        same = saved.host.rstrip("/") == typed.address.strip().rstrip("/")
        if typed.with_key == bool(saved.api_key) and same:
            if typed.with_key or saved.username == typed.user.strip():
                return saved, True
    if not typed.with_key and not secret.strip():
        commanded = with_saved_command(name, typed.address, typed.user)
        if commanded is not None:
            return commanded, False
    if saved is None:
        if typed.with_key and not secret.strip():
            raise InvalidInputError("Type the API key.")
        config = build_connection_config(
            host=typed.address,
            username=typed.user,
            password=typed.password,
            api_key=typed.api_key if typed.with_key else "",
        )
        return config, False
    what = "API key" if typed.with_key else "password"
    if typed.with_key != bool(saved.api_key):
        raise InvalidInputError(f"Type the {what}: none is saved.")
    raise InvalidInputError(
        f"Type the {what} again: the saved one is for the saved address and "
        "user."
    )


def _plan_write(typed: Typed, config: QbitConfig, kept: bool) -> None:
    """Plan the write of an instance as `save_tried` will make it, and drop
    it: what it would refuse is raised before anything is sent."""
    if typed.name is None:
        return
    rename = None
    if typed.previous not in (None, typed.name):
        rename = plan_instance_rename(typed.previous, typed.name)
    if not kept:
        replacing = typed.previous is not None
        plan_instance_save(
            typed.name, config, replacing=replacing, after=rename
        )


class _GivenUp(Exception):
    """A wait that is no longer wanted."""


def _aside(work: Callable[[], object], going: Callable[[], bool]) -> None:
    """Run `work` on a thread of its own, waited for only while `going`."""
    done = threading.Event()
    failed: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as error:
            failed.append(error)
        finally:
            done.set()

    threading.Thread(target=run, daemon=True).start()
    while not done.wait(_LOOK_SECONDS):
        if not going():
            raise _GivenUp
    if failed:
        raise failed[0]


def _with_command_password(
    config: QbitConfig, wanted: Callable[[], bool]
) -> QbitConfig:
    """`config` with the password its command gives, when it has one, waited
    for only while `wanted`."""
    if not awaits_password_command(config):
        return config
    # Asked for by the user: a command that failed runs again.
    forget_failed_password_commands()
    given: list[QbitConfig] = []
    _aside(lambda: given.append(with_password(config)), wanted)
    return given[0]


def try_typed(
    typed: Typed,
    hold: Callable[[Callable[[], bool]], AbstractContextManager[object]],
    wanted: Callable[[], bool],
) -> Tried:
    """Sign in once with what was typed. Writes nothing.

    `hold` keeps the requests of the instances in use back meanwhile: the
    settings of a try are those of the whole process. The try is given up
    after `TRY_SECONDS`, or once `wanted` returns False, and nothing more is
    sent then. Raises `ConfigError` or `InvalidInputError` for what cannot be
    saved, before anything is sent.
    """
    if typed.name is not None and typed.name != typed.previous:
        check_instance_save(typed.name, replacing=False)
    # A sheet without a name writes the default instance of a list.
    name = typed.previous or typed.name or named_instance() or "default"
    config, kept = _build(typed, name)
    _plan_write(typed, config, kept)
    exported = contradicting_host_variable(name, config.host)
    if exported:
        raise ConfigError(
            f"{exported} is exported by this shell and names another "
            "instance. Unset it, then start qbit-ops again."
        )
    if not kept and not awaits_password_command(config):
        unused = unused_secret_reason(
            name, typed.name or name, config.host, with_key=typed.with_key
        )
        if unused:
            raise ConfigError(unused)
    try:
        # Apart: what is saved never holds the password of a command.
        signing = _with_command_password(config, wanted)
    except _GivenUp:
        return Tried(Outcome.UNANSWERED, config)
    caught: list[Exception] = []
    version: list[str] = []
    signed_in = threading.Event()
    attempts: list[ConnectionAttempt] = []
    deadline = time.monotonic() + TRY_SECONDS

    def going() -> bool:
        return wanted() and time.monotonic() < deadline

    def factory(settings: QbitConfig) -> Any:
        try:
            client = create_qbit_client(
                settings, request_timeout=TRY_SECONDS, send_while=going
            )
        except Exception as error:
            caught.append(error)
            raise
        signed_in.set()
        with suppress(Exception):
            said = read_server_versions(client)[0] or ""
            version.append(said.strip().lstrip("v")[:_VERSION_LENGTH])
        return client

    def sign_in() -> None:
        attempts.append(try_connection(signing, client_factory=factory))

    try:
        renamed = typed.previous is not None and typed.name not in (
            None,
            typed.previous,
        )
        with (
            hold(going),
            settings_for_a_try(config.host, name, renamed=renamed),
        ):
            _aside(sign_in, going)
    except _GivenUp:
        if not signed_in.is_set():
            return Tried(
                Outcome.UNANSWERED,
                config,
                why="No answer in time.",
                kept=kept,
            )
        return Tried(Outcome.CONNECTED, config, kept=kept)
    attempt = attempts[0]
    if attempt.ok:
        said = version[0] if version else ""
        return Tried(Outcome.CONNECTED, config, version=said, kept=kept)
    error = caught[-1] if caught else None
    why = failure_text(error) if error else attempt.detail or ""
    why = why.replace(f" at {redact_host(config.host)}", "")
    outcome = Outcome.FAILED
    if isinstance(error, QbitAuthenticationError):
        outcome = Outcome.REFUSED
    elif isinstance(error, QbitConnectionError) and why.startswith(_UNANSWERED):
        outcome = Outcome.UNANSWERED
    why = why.replace(HOST_VARIABLE, "Address")
    return Tried(outcome, config, why=why, kept=kept)


def save_tried(
    typed: Typed,
    tried: Tried,
    *,
    replacing: bool,
    written: Callable[[], object] = lambda: None,
) -> Saved:
    """Write the tried settings as `qbit-ops init` does, in one write with
    the rename when the sheet changed the name; with a saved secret, the
    rename alone. `written` is called once the file is, before the session
    takes anything of it.

    Raises `EnvFileExistsError` or `InstanceExistsError` unless `replacing`,
    `ConfigError` or `OSError` when nothing could be written.
    """
    name, config = typed.name, tried.config
    rename = None
    if name is not None and typed.previous not in (None, name):
        rename = plan_instance_rename(typed.previous, name)
    renamed = list(rename.warnings) if rename else []
    if tried.kept:
        path = rename.apply() if rename else trusted_env_file()
        warnings: list[str] = []
    elif name is None:
        # The file the commands read: `QBIT_OPS_ENV_FILE`, else the user one.
        target = trusted_env_file()
        warnings = []

        def merge(existing: str, connection: str) -> str:
            check_instance_list(target, existing, config.host)
            return keep_other_lines(
                config.host, existing, connection, warnings=warnings
            )

        path = write_connection_env_file(
            target, config, force=replacing, merge=merge
        )
    else:
        edit = plan_instance_save(
            name,
            config,
            replacing=replacing or typed.previous is not None,
            after=rename,
        )
        path, warnings = edit.apply(), list(edit.warnings)
    # Saving is how the user asks again, a failed password command with it.
    forget_failed_password_commands()
    sources = (
        collect_masking_sources(path)
        if name is None
        else instance_masking_sources(name, path)
    )
    warnings = renamed + warnings + [source.message for source in sources]
    written()
    host = config.host
    # The next connections take the proxy and certificate of the file as
    # written, and no longer those whose line is gone.
    with suppress(ConfigError, InvalidInputError, OSError):
        if name is None:
            host = load_qbit_config().host
        else:
            host = load_saved_instance(name).host
    return Saved(path, host, tuple(warnings))


def home_path(path: Path) -> str:
    """`path` with the home folder written `~`."""
    home = os.path.expanduser("~")
    text = str(path)
    return f"~{text[len(home):]}" if text.startswith(home + os.sep) else text


def already_there(error: Exception) -> tuple[str, ...]:
    """What to say, line by line, when saving stopped on settings already
    there; nothing for another failure."""
    if isinstance(error, EnvFileExistsError):
        # The path goes on a line of its own: it may be any length.
        return ("This file already exists:", home_path(error.path))
    if isinstance(error, InstanceExistsError):
        return ("These settings already exist.",)
    return ()

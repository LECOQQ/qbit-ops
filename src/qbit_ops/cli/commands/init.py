"""Register the root-level `init` command: guided connection setup."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from qbit_core.config import ANY_CREDENTIALS, HOST_VARIABLE, QbitConfig
from qbit_core.errors import ErrorCategory, InvalidInputError
from qbit_core.features.connection_setup import (
    DEFAULT_HOST,
    DEFAULT_USERNAME,
    ConnectionAttempt,
    EnvFileExistsError,
    build_connection_config,
    try_connection,
    write_connection_env_file,
)
from qbit_core.features.status import redact_host
from qbit_core.shared.private_file import private_mode_note
from qbit_ops import REPOSITORY_NOTICE
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.instance_option import new_instance_name
from qbit_ops.cli.usage_errors import SecretReadingCommand
from qbit_ops.config import (
    ConfigError,
    InstanceExistsError,
    check_env_file_replaceable,
    check_env_text_replaceable,
    check_instance_save,
    collect_masking_sources,
    common_settings_in_use,
    instance_host_variable,
    keep_other_lines,
    named_instance,
    plan_instance_save,
    select_instance,
    settings_for_a_try,
    shell_host_contradicts,
    trusted_env_file,
    with_password,
    with_saved_command,
)


def register(app: typer.Typer) -> None:
    @app.command(
        **with_examples(
            "qbit-ops init",
            "qbit-ops init --instance seedbox",
            cls=SecretReadingCommand,
        )
    )
    @error_boundary.catch_internal_errors
    def init(
        force: Annotated[
            bool,
            typer.Option(
                "--force",
                help="Replace an existing configuration.",
            ),
        ] = False,
        instance: Annotated[
            str | None,
            typer.Option(
                "--instance",
                metavar="NAME",
                callback=new_instance_name,
                help="Set up this instance beside the others.",
            ),
        ] = None,
    ) -> None:
        """Set up the qBittorrent connection, interactively.

        Asks for the host and an API key, or a user and password, tests
        them, and saves them. With --instance, the other instances stay,
        and --force is needed only to replace the one named. Needs a
        terminal; for scripts, set QBIT_HOST with QBIT_API_KEY (or
        QBIT_USER and QBIT_PASSWORD) in the environment instead.
        """
        # The file the commands read: `QBIT_OPS_ENV_FILE`, else the user one.
        target = trusted_env_file()

        if not rendering.is_interactive_terminal():
            error_boundary.fail(
                f"'init' needs a terminal. Set {HOST_VARIABLE} with "
                f"{ANY_CREDENTIALS} in the environment instead.",
                ErrorCategory.CONFIGURATION,
            )

        if instance is not None:
            select_instance(instance, new=True)
            _check_instance(instance, force=force)
            _name_shared_settings()
        else:
            if os.path.exists(target) and not force:
                _fail_already_exists(target)
            with _refusing_unwritable(target):
                check_env_file_replaceable(target)

        config = _prompt_for_config(instance or named_instance() or "default")
        _refuse_contradicted_host(config.host)
        attempt = _test_connection(config)

        if not attempt.ok and not rendering.confirm("Save anyway?"):
            rendering.print_cancelled()
            raise typer.Exit(code=ExitCode.SUCCESS)

        if instance is None:
            _write(target, config, force=force)
        else:
            _write_instance(instance, config, force=force)


def _fail_already_exists(path: Path) -> NoReturn:
    error_boundary.fail(
        f"{path} already exists. Use --force to overwrite it.",
        ErrorCategory.CONFIGURATION,
    )


@contextmanager
def _refusing_unwritable(path: Path) -> Iterator[None]:
    """A file that cannot be kept or replaced ends the command, said."""
    try:
        yield
    except OSError as error:
        error_boundary.fail(
            f"Could not write {path}: {error}", ErrorCategory.CONFIGURATION
        )


def _refuse_contradicted_host(host: str) -> None:
    """Stop before the test and the write when the shell exports a host for
    another instance: the saved file would not be the one in use."""
    if shell_host_contradicts(host):
        error_boundary.fail(
            f"{instance_host_variable()} is exported by this shell and names "
            "another instance, so nothing was tested or written. Unset it, "
            "then run 'init' again.",
            ErrorCategory.CONFIGURATION,
        )


def _check_instance(name: str, *, force: bool) -> None:
    """Stop before anything is asked when `name` cannot be saved."""
    try:
        check_instance_save(name, replacing=force)
    except InstanceExistsError as error:
        _fail_instance_exists(error)


def _name_shared_settings() -> None:
    """Say what the instance being set up takes from the common settings."""
    shared = common_settings_in_use()
    if shared:
        rendering.print_warning(
            "These settings are common to every instance and apply to this "
            f"one too: {', '.join(shared)}."
        )


def _fail_instance_exists(error: InstanceExistsError) -> NoReturn:
    error_boundary.fail(
        f"{error} Use --force to replace it.", ErrorCategory.CONFIGURATION
    )


def _prompt_for_config(name: str) -> QbitConfig:
    """Ask for the host and a way to authenticate, re-asking on a locally
    invalid answer. An empty API key means a user and a password, unless a
    command gives the password of the instance `name`."""
    while True:
        host = rendering.prompt_line("Host", default=DEFAULT_HOST)
        api_key = rendering.prompt_secret(
            "API key (qBittorrent 5.2+; leave empty for a user and password)"
        )
        user = password = ""
        try:
            if not api_key.strip():
                user = rendering.prompt_line("User", default=DEFAULT_USERNAME)
                commanded = with_saved_command(name, host, user)
                if commanded is not None:
                    source, more = commanded.variable, ""
                    if commanded.origin is None:
                        source += ", exported by this shell,"
                        more = " Another shell needs it too."
                    rendering.print_notice(
                        f"{source} gives the password: none is asked, nor "
                        f"saved.{more}"
                    )
                    return commanded
                password = rendering.prompt_secret("Password")
            return build_connection_config(
                host=host, username=user, password=password, api_key=api_key
            )
        except InvalidInputError as error:
            rendering.print_warning(str(error))


def _test_connection(config: QbitConfig) -> ConnectionAttempt:
    enabled = rendering.progress_enabled(
        interactive=rendering.is_interactive_terminal()
    )
    address = redact_host(config.host)
    with rendering.transient_spinner(f"Testing {address}...", enabled=enabled):
        with settings_for_a_try(config.host):
            try:
                attempt = try_connection(with_password(config))
            except (ConfigError, InvalidInputError) as error:
                attempt = ConnectionAttempt(ok=False, detail=str(error))

    if attempt.ok:
        rendering.print_notice(f"Testing {address} ... ✓")
    else:
        rendering.print_notice(f"Testing {address} ... ✗")
        rendering.print_warning(attempt.detail or "Connection failed.")
    return attempt


def _write(target: Path, config: QbitConfig, *, force: bool) -> None:
    warnings: list[str] = []

    def merge(existing: str, connection: str) -> str:
        check_env_text_replaceable(target, existing, config.host)
        return keep_other_lines(
            config.host, existing, connection, warnings=warnings
        )

    try:
        with _refusing_unwritable(target):
            written = write_connection_env_file(
                target, config, force=force, merge=merge
            )
    except EnvFileExistsError as error:
        _fail_already_exists(error.path)

    _report_written(written, warnings)


def _write_instance(name: str, config: QbitConfig, *, force: bool) -> None:
    try:
        edit = plan_instance_save(name, config, replacing=force)
    except InstanceExistsError as error:
        _fail_instance_exists(error)
    _report_written(edit.apply(), list(edit.warnings))


def _report_written(written: Path, warnings: list[str]) -> None:
    rendering.print_notice(f"Wrote {written}{private_mode_note()}")
    for source in collect_masking_sources(written):
        warnings.append(source.message)
    for warning in warnings:
        rendering.print_warning(warning)
    rendering.print_notice(REPOSITORY_NOTICE)

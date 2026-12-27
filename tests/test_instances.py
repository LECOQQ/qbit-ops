from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.errors import InvalidInputError
from qbit_core.instances import (
    QbitInstance,
    instances_from_environment,
    validate_instance_name,
)
from qbit_ops import app_services
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.config import (
    ConfigError,
    MissingVariablesError,
    UnknownInstanceError,
    _forget_project_env_history,
    keep_other_lines,
    listed_instances,
    load_qbit_config,
    select_instance,
    shell_host_contradicts,
    with_password,
)

_SECRET = "s3cret-value-never-in-messages"
_FIELD = {"HOST": "host", "USER": "username", "PASSWORD": "password"}


def _env(**extra: str) -> dict[str, str]:
    return dict(extra)


def test_without_declaration_one_default_instance() -> None:
    env = _env(QBIT_HOST="http://h:8080", QBIT_USER="u", QBIT_PASSWORD="p")

    assert instances_from_environment(env) == (
        QbitInstance("default", QbitConfig("http://h:8080", "u", "p")),
    )


def test_blank_declaration_is_treated_as_absent() -> None:
    env = _env(
        QBIT_INSTANCES="  ", QBIT_HOST="h", QBIT_USER="u", QBIT_PASSWORD="p"
    )

    assert [i.name for i in instances_from_environment(env)] == ["default"]


def test_named_instances_keep_declaration_order() -> None:
    env = _env(
        QBIT_INSTANCES="main, share-wood",
        QBIT_MAIN_HOST="http://a",
        QBIT_MAIN_USER="ua",
        QBIT_MAIN_PASSWORD="pa",
        QBIT_SHARE_WOOD_HOST="http://b",
        QBIT_SHARE_WOOD_USER="ub",
        QBIT_SHARE_WOOD_PASSWORD="pb",
        QBIT_HOST="ignored",
    )

    assert instances_from_environment(env) == (
        QbitInstance("main", QbitConfig("http://a", "ua", "pa")),
        QbitInstance("share-wood", QbitConfig("http://b", "ub", "pb")),
    )


def test_missing_variables_are_all_named_without_values() -> None:
    env = _env(
        QBIT_INSTANCES="main", QBIT_MAIN_HOST="http://a", QBIT_MAIN_USER=" "
    )

    with pytest.raises(InvalidInputError) as caught:
        instances_from_environment(env)

    message = str(caught.value)
    assert "QBIT_MAIN_USER" in message
    assert "QBIT_MAIN_PASSWORD" in message
    assert "QBIT_MAIN_HOST" not in message


def test_an_instance_can_use_a_key_instead_of_the_user_and_password() -> None:
    key = "qbt_" + "instance" + "-test-" + "marker"
    env = _env(
        QBIT_INSTANCES="main,other",
        QBIT_MAIN_HOST="http://a",
        QBIT_MAIN_API_KEY=key,
        QBIT_MAIN_USER="ignored",
        QBIT_OTHER_HOST="http://b",
        QBIT_OTHER_USER="u",
        QBIT_OTHER_PASSWORD="p",
    )

    main, other = instances_from_environment(env)

    assert main.config == QbitConfig("http://a", api_key=key)
    assert other.config == QbitConfig("http://b", "u", "p")
    assert key not in repr(main)


def test_a_missing_credential_names_the_key_as_the_other_way() -> None:
    env = _env(QBIT_INSTANCES="main", QBIT_MAIN_HOST="http://a")

    with pytest.raises(InvalidInputError, match="QBIT_MAIN_API_KEY"):
        instances_from_environment(env)


def test_a_missing_host_with_a_key_does_not_advise_the_key() -> None:
    key = "qbt_" + "instance" + "-test-" + "marker"
    env = _env(QBIT_INSTANCES="main", QBIT_MAIN_API_KEY=key)

    with pytest.raises(InvalidInputError) as caught:
        instances_from_environment(env)

    message = str(caught.value)
    assert "QBIT_MAIN_HOST" in message
    assert "QBIT_MAIN_API_KEY" not in message
    assert key not in message


def test_password_value_never_leaks_into_errors() -> None:
    env = _env(
        QBIT_INSTANCES="main,main",
        QBIT_MAIN_HOST="h",
        QBIT_MAIN_USER="u",
        QBIT_MAIN_PASSWORD=_SECRET,
    )

    with pytest.raises(InvalidInputError) as caught:
        instances_from_environment(env)

    assert _SECRET not in str(caught.value)


def test_missing_default_variables_are_named() -> None:
    with pytest.raises(InvalidInputError, match="QBIT_HOST"):
        instances_from_environment({})


@pytest.mark.parametrize("variable", ["HOST", "USER", "PASSWORD"])
def test_both_readers_take_a_value_the_same_way(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variable: str
) -> None:
    for name, value in (("HOST", "h"), ("USER", "u"), ("PASSWORD", "p")):
        monkeypatch.setenv(f"QBIT_{name}", value)
    monkeypatch.setenv(f"QBIT_{variable}", f"\t edge {variable} \n")
    monkeypatch.chdir(tmp_path)

    [instance] = instances_from_environment(os.environ)

    assert instance.config == load_qbit_config()
    assert instance.config == replace(
        QbitConfig("h", "u", "p"), **{_FIELD[variable]: f"edge {variable}"}
    )


@pytest.mark.parametrize("declared", ["main,main", "a-b,a_b"])
def test_duplicate_names_are_rejected(declared: str) -> None:
    with pytest.raises(InvalidInputError, match="unique"):
        instances_from_environment(_env(QBIT_INSTANCES=declared))


@pytest.mark.parametrize("declared", ["main,", ",main", "Main", "a b"])
def test_bad_declared_names_are_rejected(declared: str) -> None:
    with pytest.raises(InvalidInputError, match="Invalid instance name"):
        instances_from_environment(_env(QBIT_INSTANCES=declared))


@pytest.mark.parametrize("name", ["a", "main", "a-b_c9", "x" * 32])
def test_valid_names_pass_through(name: str) -> None:
    assert validate_instance_name(name) == name


@pytest.mark.parametrize("name", ["", "Main", "a b", "a.b", "x" * 33, "é"])
def test_invalid_names_raise(name: str) -> None:
    with pytest.raises(InvalidInputError):
        validate_instance_name(name)


# The application reads one instance at a time, from the file and the shell.

_DEFAULT_LINES = (
    "QBIT_HOST=http://main:1\nQBIT_USER=main-user\nQBIT_PASSWORD=main-pass\n"
)
_TWO = (
    'QBIT_INSTANCES="default,box"\n'
    + _DEFAULT_LINES
    + "QBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=box-user\n"
    "QBIT_BOX_PASSWORD=box-pass\n"
)
_MAIN = QbitConfig("http://main:1", "main-user", "main-pass")
_BOX = QbitConfig("http://box:2", "box-user", "box-pass")


@pytest.fixture
def user_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Path]:
    """The user file of an installation with nothing exported."""
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config" / "qbit-ops" / ".env"
    path.parent.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    _forget_project_env_history()
    yield path
    _forget_project_env_history()


def test_each_instance_reads_its_own_settings(user_file: Path) -> None:
    user_file.write_text(_TWO)

    assert load_qbit_config() == _MAIN
    select_instance("box")
    assert load_qbit_config() == _BOX
    assert listed_instances() == (("default", "box"), "default")


def test_the_default_instance_can_be_another_one(user_file: Path) -> None:
    user_file.write_text(_TWO + "QBIT_DEFAULT_INSTANCE=box\n")

    assert load_qbit_config() == _BOX


def test_a_first_listed_instance_is_the_default_one(user_file: Path) -> None:
    user_file.write_text(_TWO.replace("default,box", "box,default"))

    assert load_qbit_config() == _BOX


@pytest.mark.parametrize("source", ["file", "shell", "project"])
def test_a_named_instance_takes_nothing_from_the_default_one(
    monkeypatch: pytest.MonkeyPatch, user_file: Path, source: str
) -> None:
    login = f"QBIT_USER={_SECRET}\nQBIT_PASSWORD={_SECRET}\n"
    login += f"QBIT_API_KEY={_SECRET}\n"
    if source != "project":  # refused there, whatever the instance
        login += f"QBIT_PASSWORD_COMMAND={_SECRET}\n"
    lines = "QBIT_INSTANCES=default,box\nQBIT_BOX_HOST=http://box:2\n"
    if source == "file":
        lines += login
    elif source == "project":
        Path(".env").write_text(login + f"QBIT_BOX_PASSWORD={_SECRET}\n")
    else:
        for line in login.splitlines():
            monkeypatch.setenv(*line.split("="))
    user_file.write_text(lines)
    select_instance("box")

    with pytest.raises(MissingVariablesError) as error:
        load_qbit_config()

    message = str(error.value)
    assert "QBIT_BOX_USER" in message and "QBIT_BOX_PASSWORD" in message
    assert _SECRET not in message
    assert _SECRET not in os.environ.get("QBIT_BOX_PASSWORD", "")


def test_the_settings_of_other_instances_are_not_exported(
    user_file: Path,
) -> None:
    user_file.write_text(_TWO + "HTTPS_PROXY=http://proxy:3\n")

    load_qbit_config()

    assert os.environ.get("HTTPS_PROXY") == "http://proxy:3"
    assert not [name for name in os.environ if name.startswith("QBIT_")]


@pytest.mark.parametrize(
    ("variable", "selected", "expected"),
    [
        # The shell names another server for the instance read.
        ("QBIT_BOX_HOST", "box", None),
        ("QBIT_HOST", "default", None),
        # For another instance: this one keeps what the file gives.
        ("QBIT_BOX_HOST", "default", _MAIN),
        ("QBIT_HOST", "box", _BOX),
    ],
)
def test_another_exported_host_rules_the_file_out_for_its_instance(
    monkeypatch: pytest.MonkeyPatch,
    user_file: Path,
    variable: str,
    selected: str,
    expected: QbitConfig | None,
) -> None:
    user_file.write_text(_TWO)
    monkeypatch.setenv(variable, "http://elsewhere:9")
    select_instance(selected)

    if expected is None:
        with pytest.raises(ConfigError, match=variable) as error:
            load_qbit_config()
        assert "-pass" not in str(error.value)
    else:
        assert load_qbit_config() == expected


def test_each_instance_runs_its_own_password_command(user_file: Path) -> None:
    program = Path(sys.executable).as_posix()
    user_file.write_text(
        _TWO.replace("QBIT_BOX_PASSWORD=box-pass\n", "")
        + "QBIT_PASSWORD_COMMAND=never-run\n"
        + f"QBIT_BOX_PASSWORD_COMMAND='{program} -c \"print(12)\"'\n"
    )
    select_instance("box")

    assert with_password(load_qbit_config()).password == "12"


@pytest.mark.parametrize("name", ["nope", "Box", "box\nQBIT_HOST=x", "b=x"])
def test_an_unknown_instance_is_refused_with_the_names(
    user_file: Path, name: str
) -> None:
    user_file.write_text(_TWO)
    select_instance(name)

    with pytest.raises(UnknownInstanceError, match="default, box") as error:
        load_qbit_config()

    assert "-pass" not in str(error.value)


@pytest.mark.parametrize(
    "lines",
    [
        "QBIT_INSTANCES=default,all\n",
        "QBIT_INSTANCES=a-b,a_b\n",
        'QBIT_INSTANCES="default,é"\n',
        'QBIT_INSTANCES="default,a=b"\n',
        "QBIT_INSTANCES=default,box\nQBIT_DEFAULT_INSTANCE=nope\n",
    ],
)
def test_a_list_that_cannot_be_read_is_refused(
    user_file: Path, lines: str
) -> None:
    user_file.write_text(lines + _DEFAULT_LINES)

    with pytest.raises(ConfigError) as error:
        load_qbit_config()

    assert "main-pass" not in str(error.value)


@pytest.mark.parametrize("new_host", ["http://main:1", "http://moved:7"])
def test_saving_the_default_instance_keeps_the_others(
    user_file: Path, new_host: str
) -> None:
    kept = (
        "# my notes\nQBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=box-user\n"
        "UNKNOWN=1\nQBIT_BOX_PASSWORD=box-pass\nBROKEN='\n"
    )
    existing = "QBIT_INSTANCES=default,box\n" + _DEFAULT_LINES + kept
    connection = f'QBIT_HOST="{new_host}"\nQBIT_API_KEY="qbt_new"\n'

    result = keep_other_lines(new_host, existing, connection)

    assert result == "QBIT_INSTANCES=default,box\n" + connection + kept
    user_file.write_text(result)
    assert load_qbit_config().api_key == "qbt_new"
    select_instance("box")
    assert load_qbit_config().host == "http://box:2"


def test_saving_a_named_instance_writes_its_own_variables(
    user_file: Path,
) -> None:
    existing = _TWO + "QBIT_BOX_PASSWORD_COMMAND=pass-box\n"
    user_file.write_text(existing)
    select_instance("box")
    warnings: list[str] = []

    result = keep_other_lines(
        "http://moved:7",
        existing,
        'QBIT_HOST="http://moved:7"\nQBIT_USER="n"\nQBIT_PASSWORD="p\nq"\n',
        warnings=warnings,
    )

    assert result == 'QBIT_INSTANCES="default,box"\n' + _DEFAULT_LINES + (
        'QBIT_BOX_HOST="http://moved:7"\nQBIT_BOX_USER="n"\n'
        'QBIT_BOX_PASSWORD="p\nq"\n'
    )
    assert len(warnings) == 1 and "QBIT_BOX_PASSWORD_COMMAND" in warnings[0]


def test_new_lines_go_above_a_line_that_would_swallow_them(
    user_file: Path,
) -> None:
    existing = "QBIT_INSTANCES=default,box\nBROKEN='\n"
    user_file.write_text(existing)

    result = keep_other_lines(
        "http://main:1",
        existing,
        'QBIT_HOST="http://main:1"\nQBIT_API_KEY="qbt_new"\n',
    )

    assert result.endswith(existing)
    user_file.write_text(result)
    assert load_qbit_config().api_key == "qbt_new"


def test_nothing_is_saved_over_a_list_that_cannot_be_read(
    user_file: Path,
) -> None:
    existing = "QBIT_INSTANCES=all\n" + _DEFAULT_LINES
    user_file.write_text(existing)
    warnings: list[str] = []

    assert keep_other_lines("h", existing, "x", warnings=warnings) == existing
    assert len(warnings) == 1


# `--instance`, on every command.


def _commands(group: Any, path: tuple[str, ...] = ()) -> Iterator[tuple]:
    for name, command in group.commands.items():
        if hasattr(command, "commands"):
            yield from _commands(command, (*path, name))
        else:
            yield (*path, name), command


_COMMANDS = dict(_commands(typer.main.get_command(app)))


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch) -> list[QbitConfig]:
    """The configuration of each client a command asked for; none is made."""
    asked: list[QbitConfig] = []

    def refuse(config: QbitConfig, **_: object) -> None:
        asked.append(config)
        raise RuntimeError("no client in this test")

    monkeypatch.setattr(app_services, "_create_qbit_client", refuse)
    return asked


def _said(output: str) -> str:
    """`output` without the frame and the wrapping of a usage error."""
    return " ".join(output.replace("│", " ").split())


@pytest.mark.parametrize("path", sorted(_COMMANDS), ids=" ".join)
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("nope", "Unknown instance 'nope'; the instances are: default, box."),
        ("all", "one instance at a time"),
        ("default,box", "one instance at a time"),
    ],
)
def test_every_command_refuses_an_instance_it_cannot_read(
    runner: CliRunner,
    user_file: Path,
    clients: list[QbitConfig],
    path: tuple[str, ...],
    value: str,
    expected: str,
) -> None:
    user_file.write_text(_TWO)

    result = runner.invoke(app, [*path, "--instance", value])

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert expected in _said(result.output)
    assert "main-pass" not in result.output and "box-pass" not in result.output
    assert clients == []


def test_a_command_reads_the_instance_named_then_the_default_one(
    runner: CliRunner, user_file: Path, clients: list[QbitConfig]
) -> None:
    user_file.write_text(_TWO)

    runner.invoke(app, ["connection", "check", "--instance", "box"])
    runner.invoke(app, ["connection", "check"])

    assert clients == [_BOX, _MAIN]


def test_completion_follows_the_default_instance(user_file: Path) -> None:
    user_file.write_text(_TWO)
    command = _COMMANDS["connection", "check"]

    command.make_context("check", ["--instance", "box"], resilient_parsing=True)

    assert load_qbit_config() == _MAIN


@pytest.mark.parametrize("chosen_by", ["the file", "the option"])
def test_the_exported_host_is_compared_with_that_of_the_instance(
    user_file: Path, monkeypatch: pytest.MonkeyPatch, chosen_by: str
) -> None:
    if chosen_by == "the file":
        user_file.write_text(_TWO + "QBIT_DEFAULT_INSTANCE=box\n")
    else:
        user_file.write_text(_TWO)
        select_instance("box")

    monkeypatch.setenv("QBIT_HOST", "http://main:1")
    assert not shell_host_contradicts(_BOX.host)
    monkeypatch.setenv("QBIT_BOX_HOST", "http://elsewhere:9")
    assert shell_host_contradicts(_BOX.host)

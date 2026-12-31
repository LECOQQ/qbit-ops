from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Callable, Iterator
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
from qbit_ops.cli.instance_option import reads_several
from qbit_ops.config import (
    ConfigError,
    MissingVariablesError,
    UnknownInstanceError,
    _forget_project_env_history,
    check_instance_save,
    describe_instances,
    keep_other_lines,
    listed_instances,
    load_qbit_config,
    plan_instance_rename,
    plan_instance_save,
    select_instance,
    shell_host_contradicts,
    with_password,
)
from tests.support import make_interactive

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
    "QBIT_HOST=http://main:1\nQBIT_USER=main-user\n"
    "QBIT_PASSWORD=UNMISTAKABLE-MAIN-PASS\n"
)
_TWO = (
    'QBIT_INSTANCES="default,box"\n'
    + _DEFAULT_LINES
    + "QBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=box-user\n"
    "QBIT_BOX_PASSWORD=UNMISTAKABLE-BOX-PASS\n"
)
_MAIN = QbitConfig("http://main:1", "main-user", "UNMISTAKABLE-MAIN-PASS")
_BOX = QbitConfig("http://box:2", "box-user", "UNMISTAKABLE-BOX-PASS")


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
        assert "UNMISTAKABLE" not in str(error.value)
    else:
        assert load_qbit_config() == expected


def test_each_instance_runs_its_own_password_command(user_file: Path) -> None:
    program = Path(sys.executable).as_posix()
    user_file.write_text(
        _TWO.replace("QBIT_BOX_PASSWORD=UNMISTAKABLE-BOX-PASS\n", "")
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

    assert "UNMISTAKABLE" not in str(error.value)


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

    assert "UNMISTAKABLE-MAIN-PASS" not in str(error.value)


@pytest.mark.parametrize("new_host", ["http://main:1", "http://moved:7"])
def test_saving_the_default_instance_keeps_the_others(
    user_file: Path, new_host: str
) -> None:
    kept = (
        "# my notes\nQBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=box-user\n"
        "UNKNOWN=1\nQBIT_BOX_PASSWORD=UNMISTAKABLE-BOX-PASS\nBROKEN='\n"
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


# `--instance`, on every command that reads an instance.


def _commands(group: Any, path: tuple[str, ...] = ()) -> Iterator[tuple]:
    for name, command in group.commands.items():
        if hasattr(command, "commands"):
            yield from _commands(command, (*path, name))
        else:
            yield (*path, name), command


_COMMANDS = dict(_commands(typer.main.get_command(app)))
# They name their instance by argument, and read none.
_ON_THE_LIST = {
    ("connection", verb) for verb in ("list", "rename", "remove", "default")
}
# It reads the crontab only.
_ON_THE_CRONTAB = {("history", "unschedule")}
# `init --instance` names the instance to set up, which may be a new one.
_READING = sorted(set(_COMMANDS) - _ON_THE_LIST - _ON_THE_CRONTAB - {("init",)})


def test_only_the_commands_that_read_no_instance_take_no_option() -> None:
    without = {
        path
        for path, command in _COMMANDS.items()
        if not any(param.name == "instance" for param in command.params)
    }

    assert without == _ON_THE_LIST | _ON_THE_CRONTAB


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


# Those that declared several instances. A new command is not on the list:
# it refuses them until it declares it can.
_SEVERAL = {
    ("torrents", *verb.split())
    for verb in (
        "pause",
        "resume",
        "start",
        "reannounce",
        "delete",
        "category set",
        "category clear",
        "tag add",
        "tag remove",
        "throttle",
    )
} | {
    ("trackers", verb)
    for verb in ("add-if-present", "remove", "replace", "replace-passkey")
}
# The reads that gather from each instance.
_SEVERAL |= {
    ("status",),
    ("report",),
    ("peers",),
    ("history", "record"),
    ("history", "schedule"),
    ("torrents", "list"),
    ("torrents", "search"),
    ("torrents", "categories"),
    ("torrents", "stats"),
    ("trackers", "list"),
    ("trackers", "status"),
}


def test_only_declared_commands_take_several_instances() -> None:
    declared = {
        path for path, command in _COMMANDS.items() if reads_several(command)
    }

    assert declared == _SEVERAL


@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        pytest.param(path, value, expected, id=f"{value}-{' '.join(path)}")
        for value, expected, paths in (
            (
                "nope",
                "Unknown instance 'nope'; the instances are: default, box.",
                _READING,
            ),
            ("all", "one instance at a time", sorted(set(_READING) - _SEVERAL)),
            (
                "default,box",
                "one instance at a time",
                sorted(set(_READING) - _SEVERAL),
            ),
        )
        for path in paths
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
    assert (
        "UNMISTAKABLE-MAIN-PASS" not in result.output
        and "UNMISTAKABLE-BOX-PASS" not in result.output
    )
    assert clients == []


def test_a_command_reads_the_instance_named_then_the_default_one(
    runner: CliRunner, user_file: Path, clients: list[QbitConfig]
) -> None:
    user_file.write_text(_TWO)

    runner.invoke(app, ["connection", "check", "--instance", "box"])
    runner.invoke(app, ["connection", "check"])

    assert clients == [_BOX, _MAIN]


def test_the_connection_check_names_where_the_settings_come_from(
    runner: CliRunner, user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        app_services, "_create_qbit_client", lambda config, **_: object()
    )
    user_file.write_text(_TWO)
    from_file = runner.invoke(app, ["connection", "check"])
    user_file.unlink()
    monkeypatch.setenv("QBIT_HOST", "http://qbit.example:8080")
    monkeypatch.setenv("QBIT_USER", "user")
    monkeypatch.setenv("QBIT_PASSWORD", "pass")
    from_shell = runner.invoke(app, ["connection", "check"])

    assert f"the settings of {user_file}." in from_file.stdout
    assert "the settings of the environment." in from_shell.stdout


def test_the_tui_reads_the_instance_named_for_as_long_as_it_runs(
    runner: CliRunner,
    user_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_file.write_text(_TWO)
    asked: list[QbitConfig] = []
    hosts: list[str] = []
    monkeypatch.setattr(
        app_services,
        "_create_qbit_client",
        lambda config, **_: asked.append(config),
    )

    def launch(
        *, client_factory: Callable[[], object], host: str, **_: object
    ) -> None:
        hosts.append(host)
        client_factory()
        client_factory()  # a later refresh, which reads the settings again

    monkeypatch.setattr("qbit_ops.tui.canvas.app.run_canvas", launch)

    result = runner.invoke(app, ["tui", "--instance", "box"])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert hosts == [_BOX.host]
    assert asked == [_BOX, _BOX]


@pytest.mark.parametrize(
    ("started", "changed", "kept"),
    [
        (_TWO, _TWO + "QBIT_DEFAULT_INSTANCE=box\n", _MAIN),
        (_DEFAULT_LINES, _TWO + "QBIT_DEFAULT_INSTANCE=box\n", _MAIN),
        (_TWO + "QBIT_DEFAULT_INSTANCE=box\n", _TWO, _BOX),
    ],
    ids=["two", "one", "box-by-default"],
)
def test_a_tui_session_keeps_the_instance_it_started_with(
    runner: CliRunner,
    user_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: str,
    changed: str,
    kept: QbitConfig,
) -> None:
    user_file.write_text(started)
    asked: list[QbitConfig] = []
    monkeypatch.setattr(
        app_services,
        "_create_qbit_client",
        lambda config, **_: asked.append(config),
    )

    def launch(*, client_factory: Callable[[], object], **_: object) -> None:
        client_factory()
        user_file.write_text(changed)
        client_factory()

    monkeypatch.setattr("qbit_ops.tui.canvas.app.run_canvas", launch)

    result = runner.invoke(app, ["tui"])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert asked == [kept, kept]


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


# The changes to the list of instances: `init --instance` and `connection`.

_ONE = (
    "# my notes\n"
    "\n"
    "QBIT_HOST=http://main:1\n"
    "QBIT_USER=main-user\n"
    "QBIT_PASSWORD=UNMISTAKABLE-MAIN-PASS  # the house one\n"
    "UNKNOWN=kept\n"
)
_COMMENTED = (
    "# my notes\n"
    "QBIT_INSTANCES=default,box  # both\n" + _DEFAULT_LINES + "\n# the box\n"
    "QBIT_BOX_HOST=http://box:2\n"
    "QBIT_BOX_USER=box-user\n"
    "QBIT_BOX_PASSWORD=UNMISTAKABLE-BOX-PASS\n"
    "UNKNOWN=kept\n"
)


@pytest.fixture
def wizard(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A person answering `init` with an API key; the labels asked."""
    asked: list[str] = []

    def line(label: str, default: str | None = None) -> str:
        asked.append(label)
        return "http://box:2"

    def secret(label: str) -> str:
        asked.append(label)
        return "UNMISTAKABLE-NEW-KEY"

    make_interactive(monkeypatch)
    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_line", line)
    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_secret", secret)
    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client",
        lambda config: object(),
    )
    return asked


def _init(runner: CliRunner, *arguments: str) -> Any:
    result = runner.invoke(app, ["init", *arguments])
    assert "UNMISTAKABLE" not in result.output
    select_instance(None)  # as in the next process
    return result


def test_init_adds_an_instance_beside_the_connection_of_the_file(
    runner: CliRunner, user_file: Path, wizard: list[str]
) -> None:
    user_file.write_text(_ONE)

    result = _init(runner, "--instance", "box")

    assert result.exit_code == ExitCode.SUCCESS, result.output
    # Every line already there stays, in its order.
    assert user_file.read_text().startswith(_ONE)
    if os.name != "nt":
        assert stat.S_IMODE(user_file.stat().st_mode) == 0o600
    assert load_qbit_config() == _MAIN
    select_instance("box")
    added = load_qbit_config()
    assert (added.host, added.api_key, added.password) == (
        "http://box:2",
        "UNMISTAKABLE-NEW-KEY",
        "",
    )


def test_init_replaces_an_instance_only_when_forced(
    runner: CliRunner, user_file: Path, wizard: list[str]
) -> None:
    user_file.write_text(_COMMENTED)

    refused = _init(runner, "--instance", "box")

    assert refused.exit_code == ExitCode.ERROR
    assert "--force" in refused.output
    assert wizard == []  # nothing was asked
    assert user_file.read_text() == _COMMENTED

    forced = _init(runner, "--instance", "box", "--force")

    assert forced.exit_code == ExitCode.SUCCESS, forced.output
    assert load_qbit_config() == _MAIN
    select_instance("box")
    assert load_qbit_config().api_key == "UNMISTAKABLE-NEW-KEY"
    assert "UNKNOWN=kept" in user_file.read_text()


def test_init_tries_a_new_address_with_what_every_instance_shares(
    runner: CliRunner,
    user_file: Path,
    wizard: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for variable in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(variable, raising=False)
    moved = _COMMENTED.replace("//box:2", "//attic:3")
    user_file.write_text(f"{moved}HTTP_PROXY=http://proxy:3128\n")
    tried_with: list[str | None] = []
    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client",
        lambda config: tried_with.append(os.environ.get("HTTP_PROXY")),
    )

    result = _init(runner, "--instance", "box", "--force")

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert tried_with == ["http://proxy:3128"]


def test_a_write_that_fails_leaves_the_file_as_it_was(
    runner: CliRunner,
    user_file: Path,
    wizard: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_file.write_text(_ONE)

    def fail(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("os.replace", fail)

    result = _init(runner, "--instance", "box")

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert "No space left on device" in result.output
    assert user_file.read_text() == _ONE
    assert list(user_file.parent.iterdir()) == [user_file]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege")
def test_a_linked_file_stays_a_link(
    runner: CliRunner, user_file: Path, tmp_path: Path
) -> None:
    target = tmp_path / "dotfiles.env"
    target.write_text(_COMMENTED)
    user_file.symlink_to(target)

    result = runner.invoke(
        app, ["connection", "default", "box", "--no-dry-run"]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert user_file.is_symlink()
    assert target.read_text() == _COMMENTED + 'QBIT_DEFAULT_INSTANCE="box"\n'


def _previewed_then_applied(
    runner: CliRunner, user_file: Path, *arguments: str
) -> str:
    """The file once `connection` `arguments` is applied; the preview that
    comes first changes nothing."""
    before = user_file.read_text()
    for apply in ([], ["--no-dry-run"]):
        assert user_file.read_text() == before
        result = runner.invoke(app, ["connection", *arguments, *apply])
        assert result.exit_code == ExitCode.SUCCESS, result.output
        assert "UNMISTAKABLE" not in result.output
    return user_file.read_text()


def test_rename_moves_the_settings_of_one_instance_only(
    runner: CliRunner, user_file: Path
) -> None:
    user_file.write_text(_COMMENTED)

    result = _previewed_then_applied(runner, user_file, "rename", "box", "nas")

    assert result == _COMMENTED.replace(
        "QBIT_INSTANCES=default,box", 'QBIT_INSTANCES="default,nas"'
    ).replace("QBIT_BOX_", "QBIT_NAS_")


def test_the_default_instance_is_chosen_then_the_other_removed(
    runner: CliRunner, user_file: Path
) -> None:
    user_file.write_text(_COMMENTED)

    chosen = _previewed_then_applied(runner, user_file, "default", "box")
    removed = _previewed_then_applied(runner, user_file, "remove", "default")

    assert chosen == _COMMENTED + 'QBIT_DEFAULT_INSTANCE="box"\n'
    assert removed == chosen.replace(_DEFAULT_LINES, "").replace(
        "QBIT_INSTANCES=default,box", 'QBIT_INSTANCES="box"'
    )
    assert load_qbit_config() == _BOX


def test_removing_the_last_instance_drops_the_list(
    runner: CliRunner, user_file: Path
) -> None:
    user_file.write_text(
        "# kept\nQBIT_INSTANCES=box\nQBIT_DEFAULT_INSTANCE=box\n"
        "QBIT_BOX_HOST=http://box:2\nUNKNOWN=kept\n"
    )

    result = _previewed_then_applied(runner, user_file, "remove", "box")

    assert result == "# kept\nUNKNOWN=kept\n"


_UNREADABLE = "BROKEN='UNMISTAKABLE-LOST\n"


@pytest.mark.parametrize(
    ("content", "arguments", "expected"),
    [
        (_TWO, ["remove", "default"], "choose another default first"),
        (_TWO, ["remove", "nope"], "the instances are: default, box"),
        (_TWO, ["default", "nope"], "the instances are: default, box"),
        (_TWO, ["rename", "nope", "nas"], "the instances are: default, box"),
        (_TWO, ["rename", "box", "default"], "already an instance"),
        (
            _TWO + "QBIT_NAS_HOST=http://nas:3\n",
            ["rename", "box", "nas"],
            "already holds QBIT_NAS_HOST",
        ),
        (_TWO + _UNREADABLE, ["remove", "box"], "Line 8 of"),
        (
            _TWO + "OTHER=${QBIT_BOX_PASSWORD}\n",
            ["remove", "box"],
            "Line 8 takes its value",
        ),
        (
            "QBIT_INSTANCES=default,a-b\nQBIT_A_B_HOST=http://a:1\n"
            + _DEFAULT_LINES,
            ["rename", "default", "a_b"],
            "a_b",
        ),
        # A line that reads the name the settings arrive under.
        (
            _TWO + "OTHER=${QBIT_NAS_PASSWORD:-UNMISTAKABLE-MAIN-PASS}\n",
            ["rename", "box", "nas"],
            "Line 8 takes its value",
        ),
        (
            "QBIT_INSTANCES=box\nQBIT_BOX_HOST=http://box:2\n"
            "OTHER=${QBIT_HOST:-http://main:1}\n",
            ["rename", "box", "default"],
            "Line 3 takes its value",
        ),
        (_TWO, ["rename", "box", "all"], "kept for every instance"),
        (_TWO, ["rename", "box", "a=b"], "Invalid instance name"),
        (_TWO, ["rename", "box", "é"], "Invalid instance name"),
        (_TWO, ["rename", "box", "x\nQBIT_HOST=y"], "Invalid instance name"),
        (_TWO, ["rename", "box", ""], "Invalid instance name"),
    ],
)
def test_a_change_that_is_refused_writes_nothing(
    runner: CliRunner,
    user_file: Path,
    content: str,
    arguments: list[str],
    expected: str,
) -> None:
    user_file.write_text(content, encoding="utf-8")

    result = runner.invoke(app, ["connection", *arguments, "--no-dry-run"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert expected in _said(result.output)
    assert "UNMISTAKABLE" not in result.output
    assert user_file.read_text(encoding="utf-8") == content


@pytest.mark.parametrize(
    "name", ["all", "a,b", "a=b", "é", "Box", "x\nQBIT_HOST=y", "", "x" * 33]
)
def test_init_refuses_a_name_before_it_asks(
    runner: CliRunner, user_file: Path, wizard: list[str], name: str
) -> None:
    user_file.write_text(_ONE)

    result = _init(runner, "--instance", name)

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert wizard == []
    assert user_file.read_text() == _ONE


@pytest.mark.parametrize(
    "content",
    [
        "QBIT_INSTANCES=default,a b\nQBIT_HOST=http://main:1\n",
        "QBIT_INSTANCES=box\nQBIT_DEFAULT_INSTANCE=nope\n",
    ],
    ids=["bad-name", "default-not-listed"],
)
def test_a_forced_init_says_nothing_was_written_over_a_broken_list(
    runner: CliRunner, user_file: Path, wizard: list[str], content: str
) -> None:
    user_file.write_text(content)

    result = _init(runner, "--force")

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert "Wrote" not in result.output
    assert user_file.read_text() == content


@pytest.mark.parametrize(
    "variable", ["QBIT_INSTANCES", "QBIT_DEFAULT_INSTANCE"]
)
def test_a_list_the_shell_exports_is_not_changed_in_the_file(
    runner: CliRunner,
    user_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    user_file.write_text(_TWO)
    monkeypatch.setenv(
        variable, "default,box" if variable == "QBIT_INSTANCES" else "box"
    )

    result = runner.invoke(app, ["connection", "remove", "box", "--no-dry-run"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert f"{variable} is exported" in _said(result.output)
    assert user_file.read_text() == _TWO


def test_the_list_shows_no_secret(runner: CliRunner, user_file: Path) -> None:
    user_file.write_text(
        "QBIT_INSTANCES=default,box,key,cmd,half\n"
        + _DEFAULT_LINES
        + "QBIT_BOX_HOST=http://admin:UNMISTAKABLE-URL-PASS@box:2\n"
        "QBIT_BOX_USER=box-user\n"
        "QBIT_BOX_PASSWORD=UNMISTAKABLE-BOX-PASS\n"
        "QBIT_KEY_HOST=http://key:3\n"
        "QBIT_KEY_API_KEY=UNMISTAKABLE-KEY\n"
        "QBIT_CMD_HOST=http://cmd:4\nQBIT_CMD_USER=u\n"
        "QBIT_CMD_PASSWORD_COMMAND=UNMISTAKABLE-never-run\n"
        "QBIT_HALF_HOST=http://half:5\nQBIT_HALF_USER=u\n"
    )

    listed = runner.invoke(app, ["connection", "list", "--format", "json"])
    table = runner.invoke(app, ["connection", "list"])

    assert listed.exit_code == table.exit_code == ExitCode.SUCCESS
    assert [
        (e["name"], e["default"], e["host"], e["credentials"])
        for e in json.loads(listed.stdout)["instances"]
    ] == [
        ("default", True, "http://main:1", "user and password"),
        ("box", False, "http://box:2", "user and password"),
        ("key", False, "http://key:3", "API key"),
        ("cmd", False, "http://cmd:4", "password command"),
        ("half", False, "http://half:5", "incomplete"),
    ]
    assert "UNMISTAKABLE" not in listed.output + table.output
    assert "UNMISTAKABLE" not in repr(describe_instances())
    assert "UNMISTAKABLE" not in repr(plan_instance_rename("box", "nas"))


# What the shell gives is never dropped in silence.

_ELSEWHERE = {
    "QBIT_HOST": "http://other:9",
    "QBIT_USER": "UNMISTAKABLE-SHELL-USER",
    "QBIT_PASSWORD": "UNMISTAKABLE-SHELL-PASS",
    "QBIT_API_KEY": "UNMISTAKABLE-SHELL-KEY",
    "QBIT_PASSWORD_COMMAND": "UNMISTAKABLE-shell-command",
}
_BOX_BY_DEFAULT = _TWO + "QBIT_DEFAULT_INSTANCE=box\n"
_PAUSE = ["torrents", "pause", "--hash", "a" * 40, "--no-dry-run"]


def _export(monkeypatch: pytest.MonkeyPatch, *variables: str) -> None:
    for variable in variables:
        monkeypatch.setenv(variable, _ELSEWHERE[variable])


@pytest.mark.parametrize(
    "command", [_PAUSE, ["torrents", "list"]], ids=["mutation", "read"]
)
@pytest.mark.parametrize("variable", list(_ELSEWHERE))
def test_a_shell_connection_the_default_instance_does_not_read_is_refused(
    runner: CliRunner,
    user_file: Path,
    clients: list[QbitConfig],
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    command: list[str],
) -> None:
    user_file.write_text(_BOX_BY_DEFAULT)
    _export(monkeypatch, variable)

    result = runner.invoke(app, command)

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    said = _said(result.output)
    assert variable in said and "box" in said and "--instance" in said
    assert _ELSEWHERE[variable] not in result.output
    assert "UNMISTAKABLE" not in result.output
    assert clients == []


@pytest.mark.parametrize(
    "content",
    [
        _BOX_BY_DEFAULT,
        _TWO.replace("default,box", "box,default"),
        "QBIT_INSTANCES=default\n"
        + _DEFAULT_LINES.replace("QBIT_", "QBIT_DEFAULT_"),
    ],
    ids=["named-default", "first-listed", "prefixed-default"],
)
def test_the_refusal_names_every_variable_left_unread(
    user_file: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    user_file.write_text(content)
    _export(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")

    with pytest.raises(ConfigError) as error:
        load_qbit_config()

    message = str(error.value)
    for variable in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD"):
        assert variable in message
    assert "UNMISTAKABLE" not in message and "other:9" not in message


def test_an_instance_named_reads_past_the_shell_connection(
    runner: CliRunner,
    user_file: Path,
    clients: list[QbitConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_file.write_text(_BOX_BY_DEFAULT)
    _export(monkeypatch, *_ELSEWHERE)

    runner.invoke(app, ["connection", "check", "--instance", "box"])

    assert clients == [_BOX]


def test_an_empty_export_and_a_second_load_are_not_refused(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file.write_text(_BOX_BY_DEFAULT)
    monkeypatch.setenv("QBIT_HOST", "")

    assert load_qbit_config() == _BOX
    assert load_qbit_config() == _BOX


def test_a_first_instance_saved_does_not_drop_the_shell_host(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file.write_text("# nothing yet\n")
    plan_instance_save("box", _BOX, replacing=False).apply()
    _export(monkeypatch, "QBIT_HOST")

    with pytest.raises(ConfigError, match="QBIT_HOST"):
        load_qbit_config()


def test_doctor_reports_a_shell_connection_left_unread(
    runner: CliRunner,
    user_file: Path,
    clients: list[QbitConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_file.write_text(_BOX_BY_DEFAULT)
    _export(monkeypatch, "QBIT_HOST")

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code != ExitCode.SUCCESS
    assert "QBIT_HOST" in result.stdout and "--instance" in result.stdout
    assert "other:9" not in result.output
    assert clients == []


def test_no_tui_opens_on_a_shell_connection_left_unread(
    runner: CliRunner,
    user_file: Path,
    clients: list[QbitConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_file.write_text(_BOX_BY_DEFAULT)
    _export(monkeypatch, "QBIT_HOST")
    launched: list[object] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **options: launched.append(options),
    )

    result = runner.invoke(app, ["tui"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert launched == [] and clients == []


def test_the_mcp_server_builds_no_client_past_a_shell_connection(
    user_file: Path,
    clients: list[QbitConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = pytest.importorskip("qbit_ops.mcp.server")
    monkeypatch.setattr(server, "_cached_client", None)
    monkeypatch.setattr(server, "_refused_login", None)
    user_file.write_text(_BOX_BY_DEFAULT)
    _export(monkeypatch, "QBIT_HOST")

    with pytest.raises(ConfigError, match="QBIT_HOST"):
        server._client()

    assert clients == []


def test_the_commands_that_repair_the_list_still_run(
    runner: CliRunner, user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file.write_text(_BOX_BY_DEFAULT)
    _export(monkeypatch, *_ELSEWHERE)

    listed = runner.invoke(app, ["connection", "list"])
    changed = runner.invoke(
        app, ["connection", "default", "default", "--no-dry-run"]
    )

    assert listed.exit_code == changed.exit_code == ExitCode.SUCCESS
    assert "UNMISTAKABLE" not in listed.output + changed.output


# A list that cannot be read is told by position: its text may be a secret.

_LOGIN = "QBIT_HOST=http://main:1\nQBIT_USER=main-user\n"
_BADLY_WRITTEN = {
    "no final newline": _LOGIN
    + "QBIT_INSTANCES=default,boxQBIT_BOX_PASSWORD=UNMISTAKABLE-pw",
    "two on a line": "QBIT_INSTANCES=default,box QBIT_PASSWORD=UNMISTAKABLE"
    "-pw\n" + _LOGIN,
    "quote closed lower": 'QBIT_INSTANCES="default,box\n'
    'QBIT_BOX_PASSWORD=UNMISTAKABLE-pw\nQBIT_BOX_USER=admin"\n' + _LOGIN,
    "quote closed by a hash": 'QBIT_INSTANCES="default,box\n'
    "QBIT_PASSWORD=UNMISTAKABLE-pw\n"
    'QBIT_BOX_PASSWORD="#UNMISTAKABLE-hash"\n' + _LOGIN,
}
_ON_A_BAD_LIST = [
    ["status"],
    ["torrents", "list"],
    ["torrents", "list", "--instance", "box"],
    ["doctor", "--format", "json"],
    ["connection", "list"],
    ["connection", "default", "box", "--no-dry-run"],
    ["connection", "rename", "box", "nas", "--no-dry-run"],
    ["connection", "remove", "box", "--no-dry-run"],
    ["init", "--instance", "box"],
    ["init", "--force"],
]


def _everything(error: BaseException | None) -> str:
    """The `repr` of `error` and of every exception behind it."""
    if error is None:
        return ""
    behind = _everything(error.__cause__) + _everything(error.__context__)
    return repr(error) + behind


@pytest.mark.parametrize("command", _ON_A_BAD_LIST, ids=" ".join)
@pytest.mark.parametrize("written", list(_BADLY_WRITTEN))
def test_a_badly_written_list_is_told_by_position_only(
    runner: CliRunner,
    user_file: Path,
    clients: list[QbitConfig],
    wizard: list[str],
    written: str,
    command: list[str],
) -> None:
    user_file.write_text(_BADLY_WRITTEN[written])

    result = runner.invoke(app, command)

    said = result.output + result.stderr + _everything(result.exception)
    assert result.exit_code != ExitCode.SUCCESS
    assert "UNMISTAKABLE-pw" not in said and "UNMISTAKABLE-hash" not in said
    assert "QBIT_INSTANCES, entry 2" in _said(result.output)
    assert user_file.read_text() == _BADLY_WRITTEN[written]
    assert clients == []


@pytest.mark.parametrize(
    "lines",
    [
        *_BADLY_WRITTEN.values(),
        "QBIT_INSTANCES=unmistakable-pw,unmistakable-pw\n" + _LOGIN,
        "QBIT_INSTANCES=unmistakable-pw_,unmistakable-pw-,"
        "unmistakable-pw_\n" + _LOGIN,
        'QBIT_INSTANCES=default,box\nQBIT_DEFAULT_INSTANCE="box\n'
        'QBIT_PASSWORD=UNMISTAKABLE-pw"\n' + _LOGIN,
    ],
)
def test_no_error_on_the_list_quotes_the_file(
    user_file: Path, lines: str
) -> None:
    user_file.write_text(lines)

    for read in (load_qbit_config, listed_instances, describe_instances):
        with pytest.raises(ConfigError) as error:
            read()
        assert "unmistakable-pw" not in _everything(error.value).lower()


def test_a_badly_exported_list_is_told_by_position_only(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "default,UNMISTAKABLE-pw")

    with pytest.raises(ConfigError, match="entry 2") as error:
        load_qbit_config()

    assert "UNMISTAKABLE" not in _everything(error.value)


# Saving one instance changes nothing that another line reads from it.

_SHARED = {
    "host": "QBIT_RO_HOST=${QBIT_BOX_HOST}",
    "a setting not there yet": "QBIT_RO_PASSWORD=${QBIT_BOX_API_KEY:-x}",
    "a line of no instance": "HTTPS_PROXY=${QBIT_BOX_HOST}",
    "the password command": "QBIT_RO_PASSWORD_COMMAND="
    "${QBIT_BOX_PASSWORD_COMMAND}",
}


def _sharing(line: str) -> str:
    return (
        _TWO.replace("default,box", "default,box,ro")
        + "QBIT_BOX_PASSWORD_COMMAND=never-run\n"
        + line
        + "\n"
    )


@pytest.mark.parametrize("line", list(_SHARED.values()), ids=list(_SHARED))
def test_no_save_changes_what_another_line_reads(
    user_file: Path, line: str
) -> None:
    content = _sharing(line)
    user_file.write_text(content)
    config = QbitConfig("http://new:9", api_key="qbt_new")

    with pytest.raises(ConfigError, match="Line 9 takes its value"):
        plan_instance_save("box", config, replacing=True)

    # The setup form of the TUI, and `init` without `--instance`.
    select_instance("box")
    warnings: list[str] = []
    saved = keep_other_lines(
        config.host,
        content,
        'QBIT_HOST="http://new:9"\nQBIT_API_KEY="qbt_new"\n',
        warnings=warnings,
    )
    assert saved == content
    assert len(warnings) == 1 and "Line 9 takes its value" in warnings[0]
    assert "UNMISTAKABLE" not in warnings[0]


@pytest.mark.parametrize(
    "arguments", [["--instance", "box", "--force"], ["--force"]], ids=" ".join
)
@pytest.mark.parametrize(
    "line",
    [_SHARED["host"], _SHARED["a setting not there yet"]],
    ids=["host", "a setting not there yet"],
)
def test_init_refuses_to_change_what_another_line_reads(
    runner: CliRunner,
    user_file: Path,
    wizard: list[str],
    arguments: list[str],
    line: str,
) -> None:
    content = _sharing(line) + "QBIT_DEFAULT_INSTANCE=box\n"
    user_file.write_text(content)

    result = _init(runner, *arguments)

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert "Line 9 takes its value" in _said(result.output)
    assert user_file.read_text() == content


def test_a_new_instance_does_not_change_what_a_line_reads(
    runner: CliRunner, user_file: Path, wizard: list[str]
) -> None:
    content = _ONE + "OTHER=${QBIT_NAS_HOST:-http://main:1}\n"
    user_file.write_text(content)

    result = _init(runner, "--instance", "nas")

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert "Line 7 takes its value" in _said(result.output)
    assert wizard == []  # nothing was asked
    assert user_file.read_text() == content


@pytest.mark.parametrize(
    "content",
    [
        # One connection: nothing else reads another instance.
        _ONE + "HTTPS_PROXY=${QBIT_HOST}\n",
        # Its own lines, and a setting of an instance left as it is.
        _TWO + "QBIT_DEFAULT_INSTANCE=box\n"
        "QBIT_BOX_PASSWORD_COMMAND=never-run ${QBIT_BOX_USER}\n"
        "OTHER=${QBIT_HOST}\n",
    ],
    ids=["one-connection", "several"],
)
def test_a_reference_that_reads_the_same_still_lets_init_save(
    runner: CliRunner, user_file: Path, wizard: list[str], content: str
) -> None:
    user_file.write_text(content)

    result = _init(runner, "--force")

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert load_qbit_config().api_key == "UNMISTAKABLE-NEW-KEY"


def test_init_of_an_instance_names_the_settings_it_will_share(
    runner: CliRunner,
    user_file: Path,
    wizard: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in list(os.environ):
        if name.lower().endswith("_proxy") or name.endswith("_CA_BUNDLE"):
            monkeypatch.delenv(name)
    skip = "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"
    monkeypatch.setenv("HTTPS_PROXY", "http://u:UNMISTAKABLE-PROXY@proxy:3")
    user_file.write_text(f"{_ONE}{skip}=1\n")

    result = _init(runner, "--instance", "box")

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert skip in result.stderr and "HTTPS_PROXY" in result.stderr
    assert "REQUESTS_CA_BUNDLE" not in result.stderr
    assert "proxy:3" not in result.output


def test_removing_the_last_instance_says_which_lines_are_read_again(
    runner: CliRunner, user_file: Path
) -> None:
    user_file.write_text(
        "QBIT_INSTANCES=box\nQBIT_BOX_HOST=http://box:2\n" + _DEFAULT_LINES
    )

    preview = runner.invoke(app, ["connection", "remove", "box"])

    assert preview.exit_code == ExitCode.SUCCESS, preview.output
    said = _said(preview.output)
    assert "QBIT_HOST, QBIT_USER, QBIT_PASSWORD" in said
    assert "main:1" not in said and "UNMISTAKABLE" not in said


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (
            "QBIT_BOX_HOST=http://new:1\nQBIT_BOX_USER=new\n"
            "QBIT_BOX_PASSWORD=UNMISTAKABLE-NEW\n",
            QbitConfig("http://new:1", "new", "UNMISTAKABLE-NEW"),
        ),
        (
            "QBIT_BOX_HOST=http://new:1\n"
            "QBIT_BOX_API_KEY=qbt_UNMISTAKABLEkey00000000000000\n",
            QbitConfig(
                "http://new:1",
                "",
                "",
                api_key="qbt_UNMISTAKABLEkey00000000000000",
            ),
        ),
        (
            "QBIT_BOX_HOST=http://new:1\nQBIT_BOX_USER=new\n",
            "QBIT_BOX_PASSWORD",
        ),
    ],
    ids=["new values", "now an API key", "a line is gone"],
)
def test_a_second_read_takes_what_the_file_says_now(
    user_file: Path, now: str, expected: QbitConfig | str
) -> None:
    user_file.write_text(
        _DEFAULT_LINES + "QBIT_BOX_HOST=http://old:1\nQBIT_BOX_USER=old\n"
        "QBIT_BOX_PASSWORD=UNMISTAKABLE-OLD\n"
    )
    load_qbit_config()  # `box` is not listed yet
    user_file.write_text("QBIT_INSTANCES=default,box\n" + _DEFAULT_LINES + now)
    select_instance("box")

    if isinstance(expected, str):
        with pytest.raises(ConfigError, match=expected):
            load_qbit_config()
    else:
        assert load_qbit_config() == expected


_WINDOWS_MADE = (
    "# mine\r\n"
    "export QBIT_INSTANCES=default,box\r\n"
    "  export QBIT_DEFAULT_INSTANCE=default  # usual\r\n"
    "export QBIT_HOST=http://main:1\r\n"
    "export QBIT_BOX_HOST=http://box:2\r\n"
)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            ["default", "box"],
            _WINDOWS_MADE.replace("=default  #", '="box"  #'),
        ),
        (
            ["rename", "box", "nas"],
            _WINDOWS_MADE.replace("=default,box", '="default,nas"').replace(
                "QBIT_BOX_", "QBIT_NAS_"
            ),
        ),
        (
            ["remove", "box"],
            _WINDOWS_MADE.replace("=default,box", '="default"').replace(
                "export QBIT_BOX_HOST=http://box:2\r\n", ""
            ),
        ),
    ],
    ids=["default", "rename", "remove"],
)
def test_a_change_keeps_line_endings_and_export(
    runner: CliRunner, user_file: Path, command: list[str], expected: str
) -> None:
    user_file.write_bytes(_WINDOWS_MADE.encode())

    result = runner.invoke(
        app, ["connection", *command, "--no-dry-run"], input="y\n"
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert user_file.read_bytes() == expected.encode()


def test_a_missing_setting_names_the_file_init_would_write(
    monkeypatch: pytest.MonkeyPatch, user_file: Path, tmp_path: Path
) -> None:
    named = tmp_path / "named.env"
    named.write_text("QBIT_INSTANCES=box\n")
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(named))
    select_instance("box")

    with pytest.raises(MissingVariablesError) as error:
        load_qbit_config()

    assert str(named) in str(error.value)
    assert str(user_file) not in str(error.value)


# A password command of one instance that another takes by reference, and
# that itself reads a setting of the first.

_RO_TAKES_THE_COMMAND = (
    "QBIT_RO_HOST=http://ro:3\nQBIT_RO_USER=ro-user\n"
    "QBIT_RO_PASSWORD_COMMAND=${QBIT_BOX_PASSWORD_COMMAND}\n"
)
_COMMANDS_READING_A_SETTING = {
    "its user": "never-run ${QBIT_BOX_USER}",
    "its host": "never-run ${QBIT_BOX_HOST}",
    "a default": "never-run ${QBIT_BOX_API_KEY:-b}",
    "a line in between": "never-run ${STORE}",
}
_REPLACEMENTS = {
    "another login": QbitConfig(
        "http://box:2", "new-user", "UNMISTAKABLE-NEW-PASS"
    ),
    "an API key": QbitConfig("http://box:2", api_key="qbt_new"),
}


def _read_by(name: str) -> tuple[object, ...]:
    """The connection of `name`, its password command included."""
    select_instance(name)
    config = load_qbit_config()
    select_instance(None)
    return (
        config.host,
        config.username,
        config.password,
        config.api_key,
        getattr(config, "command", ""),
    )


@pytest.mark.parametrize(
    "replacement", list(_REPLACEMENTS.values()), ids=list(_REPLACEMENTS)
)
@pytest.mark.parametrize(
    "command",
    list(_COMMANDS_READING_A_SETTING.values()),
    ids=list(_COMMANDS_READING_A_SETTING),
)
def test_no_save_changes_a_shared_command_that_reads_the_instance(
    user_file: Path, command: str, replacement: QbitConfig
) -> None:
    content = (
        _TWO.replace("default,box", "default,box,ro")
        + ("STORE=${QBIT_BOX_USER}\n" if "STORE" in command else "")
        + f"QBIT_BOX_PASSWORD_COMMAND={command}\n"
        + _RO_TAKES_THE_COMMAND
    )
    user_file.write_text(content)
    before = _read_by("ro")

    try:
        plan_instance_save("box", replacement, replacing=True).apply()
    except ConfigError as error:
        assert "takes its value" in str(error)

    assert _read_by("ro") == before
    assert user_file.read_text() == content


def test_no_save_changes_the_shared_command_of_the_default_instance(
    user_file: Path,
) -> None:
    content = (
        "QBIT_INSTANCES=default,ro\n"
        + _DEFAULT_LINES
        + "QBIT_PASSWORD_COMMAND=never-run ${QBIT_USER}\n"
        + _RO_TAKES_THE_COMMAND.replace("QBIT_BOX_", "QBIT_")
    )
    user_file.write_text(content)

    with pytest.raises(ConfigError, match="takes its value"):
        check_instance_save("default", replacing=True)


def test_a_command_of_its_own_that_reads_the_instance_is_saved(
    user_file: Path,
) -> None:
    user_file.write_text(
        _TWO.replace("default,box", "default,box,ro")
        + "QBIT_BOX_PASSWORD_COMMAND=never-run ${QBIT_BOX_USER}\n"
        + "QBIT_RO_HOST=http://ro:3\nQBIT_RO_USER=ro-user\n"
        + "QBIT_RO_PASSWORD_COMMAND=never-run ro\n"
    )
    before = [_read_by("default"), _read_by("ro")]

    plan_instance_save(
        "box", _REPLACEMENTS["another login"], replacing=True
    ).apply()

    assert [_read_by("default"), _read_by("ro")] == before


# A list of instances written so that it cannot be read.

_UNREAD_LISTS = {
    "open quote": 'QBIT_INSTANCES="box,default',
    "open single quote": "QBIT_INSTANCES='box,default",
    "export": 'export QBIT_INSTANCES="box,default',
    "stray text": 'QBIT_INSTANCES="box,default" x',
    "no equals": "QBIT_INSTANCES box,default",
    "quoted name": "'QBIT_INSTANCES' box,default",
    "the default one": '  export  QBIT_DEFAULT_INSTANCE="box',
    "no value": "QBIT_INSTANCES",
    "no value, the default one": "QBIT_DEFAULT_INSTANCE",
    "colon": "QBIT_INSTANCES:box,default",
}
_BOX_LINES = (
    "QBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=box-user\n"
    "QBIT_BOX_PASSWORD=UNMISTAKABLE-BOX-PASS\n"
)


@pytest.mark.parametrize("named", [False, True], ids=["user file", "named"])
@pytest.mark.parametrize(
    "line", list(_UNREAD_LISTS.values()), ids=list(_UNREAD_LISTS)
)
def test_a_list_line_that_cannot_be_read_stops_everything(
    runner: CliRunner,
    user_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clients: list[QbitConfig],
    line: str,
    named: bool,
) -> None:
    path = tmp_path / "named.env" if named else user_file
    if named:
        monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(path))
    path.write_text("# mine\n\n" + line + "\n" + _DEFAULT_LINES + _BOX_LINES)

    paused = runner.invoke(app, _PAUSE)
    listed = runner.invoke(app, ["connection", "list"])

    for result in (paused, listed):
        assert result.exit_code == ExitCode.INVALID_USAGE, result.output
        assert "Line 3 of" in _said(result.output)
        assert "box,default" not in result.output
    assert clients == []


@pytest.mark.parametrize(
    "line", list(_UNREAD_LISTS.values()), ids=list(_UNREAD_LISTS)
)
def test_nothing_is_saved_over_a_list_line_that_cannot_be_read(
    runner: CliRunner, user_file: Path, wizard: list[str], line: str
) -> None:
    content = line + "\n" + _DEFAULT_LINES + _BOX_LINES
    user_file.write_text(content)

    result = _init(runner, "--force")
    warnings: list[str] = []
    saved = keep_other_lines(
        _BOX.host, content, 'QBIT_HOST="http://new:9"\n', warnings=warnings
    )

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert "Wrote" not in result.output
    assert user_file.read_text() == saved == content
    assert len(warnings) == 1 and "Line 1" in warnings[0]
    assert "box,default" not in result.output + warnings[0]


@pytest.mark.parametrize(
    "line",
    [
        '# QBIT_INSTANCES="box',
        'QBIT_INSTANCES_OLD="box',
        'QBIT_PASSWORD_HINT="see QBIT_INSTANCES',
        'OTHER="box',
        "QBIT_INSTANCES_OLD",
    ],
)
def test_another_unread_line_leaves_one_instance_as_it_was(
    user_file: Path, tmp_path: Path, line: str
) -> None:
    user_file.write_text(_ONE + line + "\n")
    # The `.env` of a folder never lists instances.
    Path(".env").write_text('QBIT_INSTANCES="box\n')

    assert load_qbit_config().host == "http://main:1"


@pytest.mark.parametrize(
    "written",
    [
        "http://box:2 QBIT_BOX_PASSWORD=UNMISTAKABLE-PASTED",
        r'"http://box:2\tUNMISTAKABLE-PASTED"',
        r'"http://box:2\nQBIT_BOX_PASSWORD=UNMISTAKABLE-PASTED"',
        "http://box:2\u00a0UNMISTAKABLE-PASTED",
        "http://box:2\u200bUNMISTAKABLE-PASTED",
        "http://box:2UNMISTAKABLE-PASTED",
        "box:2UNMISTAKABLE-PASTED",
    ],
    ids=[
        "space",
        "tab",
        "line break",
        "no-break space",
        "zero width",
        "glued",
        "glued, no scheme",
    ],
)
def test_the_list_does_not_show_what_is_pasted_after_a_host(
    runner: CliRunner, user_file: Path, written: str
) -> None:
    user_file.write_text(
        f"QBIT_INSTANCES=box\nQBIT_BOX_HOST={written}\n", encoding="utf-8"
    )

    table = runner.invoke(app, ["connection", "list"])
    listed = runner.invoke(app, ["connection", "list", "--format", "json"])

    assert table.exit_code == listed.exit_code == ExitCode.SUCCESS
    assert json.loads(listed.stdout)["instances"][0]["host"] == "(not shown)"
    assert "not shown" in table.output
    assert "UNMISTAKABLE" not in table.output + listed.output

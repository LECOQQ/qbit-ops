"""`QBIT_PASSWORD_COMMAND`: where it may come from, and what runs it.

The command of these tests is a script written in a temporary folder; each
run of it leaves a line in a trace file.
"""

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.errors import QbitConnectionError
from qbit_ops import app_services, config
from qbit_ops.cli.app import app
from qbit_ops.cli.completion_cache import (
    read_instance_vocabulary,
    record_cold_start_probe,
)
from qbit_ops.cli.completion_live import complete_live_choices
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.config import (
    ConfigError,
    PasswordCommandError,
    load_qbit_config,
    with_password,
)
from qbit_ops.mcp import server
from tests.support import make_interactive
from tests.test_mcp_server import _ask

HOST = "http://127.0.0.1:1"
OTHER_HOST = "http://127.0.0.2:1"
USER = "admin"
SECRET = "UNMISTAKABLE-FROM-COMMAND"
ARGUMENT = "UNMISTAKABLE-ARGUMENT"
WRITTEN = "UNMISTAKABLE-WRITTEN"


@dataclass
class FakeCommand:
    """A script that prints a password, and the trace of its runs."""

    folder: Path

    @property
    def trace(self) -> Path:
        return self.folder / "runs"

    def line(
        self,
        output: bytes = SECRET.encode() + b"\n",
        *,
        code: int = 0,
        name: str = "fetch",
        sleep: float = 0,
    ) -> str:
        """Write the script; return the command line that runs it."""
        self.folder.mkdir(exist_ok=True)
        script = self.folder / name
        script.write_text(
            f"#!{sys.executable}\n"
            "import os, sys, time\n"
            f"with open({str(self.trace)!r}, 'a') as trace:\n"
            "    print(os.getcwd(), sys.argv[1:], repr(sys.stdin.read()),\n"
            "          file=trace)\n"
            f"sys.stderr.write({WRITTEN!r} + '-ON-STDERR\\n')\n"
            "sys.stderr.flush()\n"
            f"time.sleep({sleep!r})\n"
            f"sys.stdout.buffer.write({output!r})\n"
            f"sys.exit({code})\n"
        )
        script.chmod(0o755)
        return shlex.join([str(script), "--token", ARGUMENT])

    @property
    def runs(self) -> list[str]:
        if not self.trace.exists():
            return []
        return self.trace.read_text().splitlines()


@pytest.fixture
def command(tmp_path):
    return FakeCommand(tmp_path / "bin")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in (
        "QBIT_HOST",
        "QBIT_USER",
        "QBIT_PASSWORD",
        "QBIT_API_KEY",
        "QBIT_PASSWORD_COMMAND",
        "QBIT_OPS_ENV_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "home").mkdir()
    (tmp_path / "folder").mkdir()
    monkeypatch.chdir(tmp_path / "folder")
    config._forget_project_env_history()
    yield
    config._forget_project_env_history()


def _write(path: Path, **lines: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(
            f'{name}="{value}"\n'.replace("\\", "\\\\")
            for name, value in lines.items()
        )
    )
    return path


def _user_file(tmp_path: Path, **lines: str) -> Path:
    return _write(tmp_path / "xdg" / "qbit-ops" / ".env", **lines)


def _folder_file(tmp_path: Path, **lines: str) -> Path:
    return _write(tmp_path / "folder" / ".env", **lines)


def _login(**more: str) -> dict[str, str]:
    return {"QBIT_HOST": HOST, "QBIT_USER": USER, **more}


def _password() -> str:
    return with_password(load_qbit_config()).password


def test_the_command_of_the_user_file_gives_the_password(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    assert _password() == SECRET
    assert len(command.runs) == 1


def test_the_command_of_the_environment_gives_the_password(
    monkeypatch, command
):
    for name, value in _login(QBIT_PASSWORD_COMMAND=command.line()).items():
        monkeypatch.setenv(name, value)

    assert _password() == SECRET
    assert len(command.runs) == 1


def test_loading_the_settings_runs_nothing(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    loaded = load_qbit_config()
    load_qbit_config(apply_settings=False)
    config.describe_password_source()
    config.describe_connection_config_source()
    config.unused_credential_variables()
    config.collect_masking_sources(config.get_user_env_file())
    with config.settings_for_a_try(HOST):
        pass

    assert command.runs == []
    assert (loaded.host, loaded.username, loaded.password) == (HOST, USER, "")
    assert SECRET not in repr(loaded)
    assert ARGUMENT not in repr(loaded)


def test_the_password_of_a_command_goes_through_the_proxy_of_the_file(
    tmp_path, command, monkeypatch
):
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    proxy = "http://proxy.invalid:3128"
    lines = _login(QBIT_PASSWORD_COMMAND=command.line(), HTTP_PROXY=proxy)
    _user_file(tmp_path, **lines)

    loaded = with_password(load_qbit_config(apply_settings=False))

    assert loaded.password == SECRET
    assert loaded.network is not None
    assert loaded.network["HTTP_PROXY"] == proxy


def test_the_command_runs_once_whatever_the_number_of_connections(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    sent: list[QbitConfig] = []
    monkeypatch.setattr(
        app_services,
        "_create_qbit_client",
        lambda loaded, **_: sent.append(loaded),
    )

    app_services.create_qbit_client()
    app_services.create_qbit_client()
    app_services.create_qbit_client(load_qbit_config())

    assert [loaded.password for loaded in sent] == [SECRET] * 3
    assert len(command.runs) == 1


def test_the_command_of_a_folder_is_refused_and_nothing_runs(tmp_path, command):
    folder_file = _folder_file(
        tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line())
    )

    with pytest.raises(ConfigError) as error:
        load_qbit_config()

    assert command.runs == []
    assert str(folder_file) in str(error.value)
    assert "QBIT_PASSWORD_COMMAND" in str(error.value)
    assert ARGUMENT not in str(error.value)


@pytest.mark.parametrize(
    "shell",
    [
        {},
        {"QBIT_PASSWORD": "typed"},
        {"QBIT_API_KEY": "qbt_" + "a" * 28},
        {"QBIT_PASSWORD_COMMAND": "true"},
        {"QBIT_HOST": OTHER_HOST},
    ],
    ids=["nothing", "password", "api-key", "command", "other-host"],
)
def test_the_command_of_a_folder_is_refused_whatever_the_shell_gives(
    tmp_path, command, monkeypatch, shell
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD="from-the-user-file"))
    _folder_file(tmp_path, QBIT_PASSWORD_COMMAND=command.line())
    for name, value in shell.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match="never run from there"):
        load_qbit_config()

    assert command.runs == []


def test_the_user_file_opened_from_its_own_folder_is_no_folder_file(
    tmp_path, command, monkeypatch
):
    user_file = _user_file(
        tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line())
    )
    monkeypatch.chdir(user_file.parent)

    assert _password() == SECRET


def test_a_folder_naming_a_host_gets_no_password_of_the_shell_command(
    tmp_path, command, monkeypatch
):
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", command.line())
    _folder_file(tmp_path, QBIT_HOST=OTHER_HOST, QBIT_USER=USER)

    with pytest.raises(ConfigError, match="QBIT_HOST"):
        load_qbit_config()

    assert command.runs == []


def test_a_folder_naming_a_host_does_not_borrow_the_command_of_the_user(
    tmp_path, command
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    _folder_file(tmp_path, QBIT_HOST=OTHER_HOST, QBIT_USER=USER)

    with pytest.raises(ConfigError, match="QBIT_PASSWORD"):
        load_qbit_config()

    assert command.runs == []


def test_a_command_kept_for_a_host_does_not_serve_another(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    monkeypatch.setenv("QBIT_HOST", OTHER_HOST)
    monkeypatch.setenv("QBIT_USER", USER)

    with pytest.raises(ConfigError) as error:
        load_qbit_config()

    assert command.runs == []
    assert "does not name the exported instance" in str(error.value)
    assert "QBIT_PASSWORD_COMMAND" in (
        config.take_ignored_connection_warning() or ""
    )


def test_the_password_of_the_environment_wins_over_the_command(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    monkeypatch.setenv("QBIT_PASSWORD", "exported")

    assert _password() == "exported"
    assert command.runs == []
    assert config.describe_password_source() == (
        "QBIT_PASSWORD in the environment"
    )


def test_the_command_wins_over_the_password_of_the_file(tmp_path, command):
    user_file = _user_file(
        tmp_path,
        **_login(
            QBIT_PASSWORD="from-the-file",
            QBIT_PASSWORD_COMMAND=command.line(),
        ),
    )

    assert _password() == SECRET
    assert config.describe_password_source() == (
        f"QBIT_PASSWORD_COMMAND in {user_file}"
    )


def test_the_command_of_the_environment_wins_over_the_password_of_the_file(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD="from-the-file"))
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", command.line())

    assert _password() == SECRET


def test_an_empty_export_turns_the_command_of_the_file_off(
    tmp_path, command, monkeypatch
):
    user_file = _user_file(
        tmp_path,
        **_login(
            QBIT_PASSWORD="from-the-file",
            QBIT_PASSWORD_COMMAND=command.line(),
        ),
    )
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", "")

    assert _password() == "from-the-file"
    assert command.runs == []
    assert config.describe_password_source() == (
        f"QBIT_PASSWORD in {user_file}"
    )


def test_a_typed_password_is_used_where_an_empty_export_turns_it_off(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    def reason() -> str | None:
        return config.unused_secret_reason(
            "default", "default", HOST, with_key=False
        )

    assert "QBIT_PASSWORD_COMMAND gives this password" in (reason() or "")
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", "")
    assert reason() is None


def test_an_api_key_leaves_the_command_alone(tmp_path, command):
    _user_file(
        tmp_path,
        **_login(
            QBIT_API_KEY="qbt_" + "a" * 28,
            QBIT_PASSWORD_COMMAND=command.line(),
        ),
    )

    assert _password() == ""
    assert command.runs == []
    assert config.describe_password_source() is None
    assert "QBIT_PASSWORD_COMMAND" in config.unused_credential_variables()


def test_a_command_of_the_shell_keeps_the_key_of_a_file_out(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, QBIT_HOST=HOST, QBIT_API_KEY="qbt_" + "a" * 28)
    monkeypatch.setenv("QBIT_USER", USER)
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", command.line())

    loaded = load_qbit_config()

    assert loaded.api_key == ""
    assert with_password(loaded).password == SECRET
    # A whole login in the shell: the key it leaves out is not worth a line.
    assert config.take_ignored_connection_warning() is None


def test_a_command_alone_in_the_shell_keeps_the_key_of_a_file_out(
    tmp_path, command, monkeypatch
):
    _user_file(tmp_path, **_login(QBIT_API_KEY="qbt_" + "a" * 28))
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", command.line())

    loaded = load_qbit_config()

    assert loaded.api_key == ""
    assert loaded.username == USER
    assert with_password(loaded).password == SECRET
    said = config.take_ignored_connection_warning()
    assert said is not None
    assert "QBIT_API_KEY" in said and "QBIT_PASSWORD_COMMAND" in said


def test_a_command_with_no_user_runs_nothing(tmp_path, command):
    _user_file(tmp_path, QBIT_HOST=HOST, QBIT_PASSWORD_COMMAND=command.line())

    with pytest.raises(ConfigError, match="QBIT_USER"):
        load_qbit_config()

    assert command.runs == []


def test_the_command_is_not_handed_to_child_processes(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    _password()

    assert "QBIT_PASSWORD_COMMAND" not in os.environ
    assert "QBIT_PASSWORD" not in os.environ


@pytest.mark.parametrize("variable", ["QBIT_OPS_ENV_FILE", "HOME"])
def test_a_file_reached_by_a_relative_path_runs_nothing(
    tmp_path, command, monkeypatch, variable
):
    if variable == "HOME":
        monkeypatch.delenv("XDG_CONFIG_HOME")
        monkeypatch.setenv("HOME", "here")
        named = Path("here/.config/qbit-ops/.env")
    else:
        monkeypatch.setenv(variable, "named.env")
        named = Path("named.env")
    _write(named, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    with pytest.raises(ConfigError, match="relative path"):
        _password()

    assert command.runs == []


def test_the_command_gets_its_arguments_and_nothing_on_its_input(
    tmp_path, command, monkeypatch
):
    line = command.line()
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))
    reading, writing = os.pipe()
    os.write(writing, b"typed-at-the-terminal")
    os.close(writing)
    saved = os.dup(0)
    os.dup2(reading, 0)
    try:
        _password()
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(reading)

    assert command.runs == [f"{tmp_path / 'home'} ['--token', '{ARGUMENT}'] ''"]


def test_no_shell_reads_the_command(tmp_path, command):
    marker = tmp_path / "shell-ran"
    line = f"{command.line()} ; touch {marker} $HOME | cat"
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))

    assert _password() == SECRET
    assert not marker.exists()
    assert command.runs[0].endswith(
        f"[{'--token'!r}, {ARGUMENT!r}, ';', 'touch', {str(marker)!r}, "
        "'$HOME', '|', 'cat'] ''"
    )


@pytest.mark.parametrize(
    ("output", "password"),
    [
        (b"pass\n", "pass"),
        (b"pass\r\n", "pass"),
        (b"pass", "pass"),
        (b" pass word \n", " pass word "),
    ],
)
def test_one_line_ending_is_taken_off(tmp_path, command, output, password):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(output)))

    assert _password() == password


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ({"output": b""}, "printed no password"),
        ({"output": b"\n"}, "printed no password"),
        ({"output": b"  \n"}, "printed no password"),
        ({"output": f"{WRITTEN}\n\n".encode()}, "more than one line"),
        ({"output": f"{WRITTEN}\nuser\n".encode()}, "more than one line"),
        ({"output": WRITTEN.encode() + b"\xff\n"}, "not UTF-8"),
        ({"output": WRITTEN.encode(), "code": 3}, "exited with code 3"),
    ],
    ids=["empty", "newline", "blank", "trailing", "two", "bytes", "code"],
)
def test_a_command_that_gives_no_password_is_a_configuration_error(
    tmp_path, command, capfd, options, said
):
    user_file = _user_file(
        tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(**options))
    )

    with pytest.raises(ConfigError, match=said) as error:
        _password()

    message = str(error.value)
    assert str(command.folder / "fetch") in message
    assert str(user_file) in message
    assert "QBIT_PASSWORD_COMMAND" in message
    assert ARGUMENT not in message
    assert WRITTEN not in message
    assert error.value.__context__ is None
    # Nothing the script wrote reaches the terminal either.
    assert capfd.readouterr() == ("", "")


def test_a_command_stopped_by_a_signal_is_said_so(tmp_path, command):
    line = command.line()
    script = command.folder / "fetch"
    script.write_text(
        script.read_text().replace(
            "sys.exit(0)", "os.kill(os.getpid(), 15); time.sleep(5)"
        )
    )
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))

    with pytest.raises(ConfigError, match="stopped by signal 15"):
        _password()


def test_a_command_that_is_too_slow_is_stopped(tmp_path, command, monkeypatch):
    monkeypatch.setattr(config, "_COMMAND_TIMEOUT_SECONDS", 1)
    started: list[config.subprocess.Popen] = []
    real = config.subprocess.Popen

    def recorded(*args, **options):
        started.append(real(*args, **options))
        return started[-1]

    monkeypatch.setattr(config.subprocess, "Popen", recorded)
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(sleep=20)))

    with pytest.raises(ConfigError, match="within 1 seconds") as error:
        _password()

    assert ARGUMENT not in str(error.value)
    assert started[0].returncode == -9


@pytest.mark.parametrize(
    ("line", "said"),
    [
        (f"qbit-ops-no-such-program {ARGUMENT}", "was not found on PATH"),
        (f"/no/such/program {ARGUMENT}", "could not be run"),
        (f"'qbit-ops-no-such-program {ARGUMENT}'", "was not found on PATH"),
        (f"'/no/such/program {ARGUMENT}'", "could not be run"),
        (f"./fetch {ARGUMENT}", "give an absolute path"),
        (f"bin/fetch {ARGUMENT}", "give an absolute path"),
        # A secret set where the program goes is never quoted back.
        (ARGUMENT, "was not found on PATH"),
        (f"/{ARGUMENT}", "could not be run"),
        (f"abc/{ARGUMENT}", "give an absolute path"),
        (f"MY-VAR={ARGUMENT} fetch", "holds a `=`"),
        (f"/bin/{ARGUMENT}= fetch", "holds a `=`"),
        (f"TOKEN={ARGUMENT} fetch", "variable assignment"),
        (f"fetch '{ARGUMENT}", "cannot be split"),
        ("''", "names no program"),
        ("' '", "names no program"),
        ("' \t' fetch", "names no program"),
    ],
    ids=[
        "bare",
        "absolute",
        "quoted",
        "quoted-absolute",
        "dot",
        "relative",
        "secret-bare",
        "secret-absolute",
        "secret-relative",
        "secret-assigned",
        "secret-equals",
        "assignment",
        "quote",
        "nothing",
        "blank",
        "blank-first",
    ],
)
def test_a_command_that_cannot_be_started_names_no_argument(
    monkeypatch, line, said
):
    for name, value in _login(QBIT_PASSWORD_COMMAND=line).items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=said) as error:
        _password()

    assert ARGUMENT not in str(error.value)
    assert "the environment" in str(error.value)


def test_a_command_holding_a_null_byte_is_refused(tmp_path):
    line = f"/bin/sh\0 {ARGUMENT}"
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))

    with pytest.raises(ConfigError, match="NUL byte") as error:
        _password()

    assert ARGUMENT not in str(error.value)


@pytest.mark.parametrize("home", ["", ".", "below"])
def test_a_relative_home_is_not_where_the_command_runs(
    tmp_path, command, monkeypatch, home
):
    (tmp_path / "folder" / "below").mkdir()
    monkeypatch.setenv("HOME", home)
    for name, value in _login(QBIT_PASSWORD_COMMAND=command.line()).items():
        monkeypatch.setenv(name, value)

    assert _password() == SECRET
    assert command.runs[0].startswith(f"{os.path.abspath(os.sep)} [")


@pytest.mark.parametrize("path", [".", "", "relative"])
def test_a_program_of_the_current_folder_is_never_found(
    tmp_path, command, monkeypatch, path
):
    folder = tmp_path / "folder"
    FakeCommand(folder).line(name="fetch")
    FakeCommand(folder / "relative").line(name="fetch")
    monkeypatch.setenv("PATH", f"{path}{os.pathsep}{tmp_path / 'absent'}")
    for name, value in _login(QBIT_PASSWORD_COMMAND="fetch").items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match="was not found on PATH"):
        _password()

    assert list(folder.rglob("runs")) == []


def test_a_name_is_found_on_the_path(tmp_path, command, monkeypatch):
    command.line(name="fetch-password")
    monkeypatch.setenv(
        "PATH", f"{command.folder}{os.pathsep}{os.environ['PATH']}"
    )
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND="fetch-password"))

    assert _password() == SECRET


def test_a_failed_command_is_not_run_again(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(code=1)))

    for _ in range(3):
        with pytest.raises(ConfigError, match="exited with code 1"):
            _password()

    assert len(command.runs) == 1


def test_the_windows_line_of_the_install_guide_reads_as_said(tmp_path):
    user_file = _user_file(tmp_path, **_login())
    with user_file.open("a") as file:
        file.write(
            "QBIT_PASSWORD_COMMAND="
            "'\"C:\\Program Files\\Vault\\vault.exe\" read qbit'\n"
        )

    loaded = load_qbit_config()

    assert isinstance(loaded, config._CommandConfig)
    assert config._split_command(loaded.command, windows=True) == [
        r"C:\Program Files\Vault\vault.exe",
        "read",
        "qbit",
    ]


@pytest.mark.parametrize(
    ("windows", "line", "words"),
    [
        (False, r"a\ b 'c d' e", ["a b", "c d", "e"]),
        (True, r"C:\tools\pass.exe show", [r"C:\tools\pass.exe", "show"]),
        (True, r'"C:\Program Files\p.exe" x', [r"C:\Program Files\p.exe", "x"]),
        (True, "p 'a b' #c", ["p", "a b", "#c"]),
    ],
)
def test_the_command_is_split_into_words(windows, line, words):
    assert config._split_command(line, windows=windows) == words


# --- what each command of qbit-ops runs -----------------------------------


@pytest.fixture
def connections(monkeypatch):
    """The configurations handed to the client, none of which connects."""
    sent: list[QbitConfig] = []

    def refuse(loaded, **_):
        sent.append(loaded)
        raise QbitConnectionError(f"no server for {loaded.password}")

    monkeypatch.setattr(app_services, "_create_qbit_client", refuse)
    return sent


def _assert_shows_no_secret(result):
    for secret in (SECRET, ARGUMENT, WRITTEN):
        assert secret not in result.stdout
        assert secret not in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["--help"],
        ["status", "--help"],
        ["torrents", "list", "--help"],
        ["doctor", "--help"],
        ["init", "--help"],
        ["tui", "--help"],
    ],
    ids=" ".join,
)
def test_help_runs_nothing(tmp_path, command, connections, arguments):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    result = CliRunner().invoke(app, arguments)

    assert result.exit_code == 0
    assert command.runs == []
    assert connections == []


@pytest.mark.parametrize("vocabulary", ["categories", "tags", "tracker_hosts"])
def test_completion_runs_nothing(tmp_path, command, connections, vocabulary):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    assert complete_live_choices(vocabulary)("") == []

    assert command.runs == []
    assert connections == []
    assert not read_instance_vocabulary(HOST).cold_start_probe_failed


def test_completion_still_answers_from_its_cache(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    record_cold_start_probe(HOST, categories=("films",), tags=())

    assert complete_live_choices("categories")("") == ["films"]
    assert command.runs == []


def test_a_listing_logs_in_with_what_the_command_prints(
    tmp_path, command, connections
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    result = CliRunner().invoke(app, ["torrents", "list"])

    assert [loaded.password for loaded in connections] == [SECRET]
    assert len(command.runs) == 1
    assert ARGUMENT not in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["torrents", "list"],
        ["status", "--watch", "--format", "jsonl"],
    ],
    ids=" ".join,
)
def test_a_command_that_fails_stops_before_any_connection(
    tmp_path, command, connections, arguments
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(code=1)))

    result = CliRunner().invoke(app, arguments)

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert "exited with code 1" in result.stderr
    assert connections == []
    assert len(command.runs) == 1
    _assert_shows_no_secret(result)


def test_status_reports_a_failed_command_as_a_configuration_fault(
    tmp_path, command, connections
):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(code=1)))

    result = CliRunner().invoke(app, ["status", "--format", "json"])

    assert "configuration_invalid" in result.stdout
    assert "exited with code 1" in result.stderr
    assert connections == []
    _assert_shows_no_secret(result)


def _doctor_checks(result):
    checks = json.loads(result.stdout)["checks"]
    return {check["code"]: check for check in checks}


def test_doctor_runs_the_command_and_says_where_the_password_is_from(
    tmp_path, command, connections
):
    user_file = _user_file(
        tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line())
    )

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    assert (
        f"The password comes from QBIT_PASSWORD_COMMAND in {user_file}."
        in _doctor_checks(result)["CFG004"]["message"]
    )
    assert [loaded.password for loaded in connections] == [SECRET]
    assert len(command.runs) == 1
    # The error of the client repeats the password: `doctor` redacts it.
    _assert_shows_no_secret(result)


def test_doctor_names_the_command_that_failed(tmp_path, command, connections):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(code=2)))

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    failed = _doctor_checks(result)["CFG001"]
    assert failed["status"] == "fail"
    said = json.dumps(failed)
    assert f"{command.folder / 'fetch'} exited with code 2" in said
    assert connections == []
    _assert_shows_no_secret(result)


def _init_as_another_user(monkeypatch, instance=None):
    """Run `init` for `HOST` and the user `another`, `typed` as password;
    what it said, whether it asked a password, those it signed in with."""
    arguments = ["init", "--force"]
    if instance:
        arguments += ["--instance", instance]
    make_interactive(monkeypatch)
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_line",
        lambda label, **_: HOST if label == "Host" else "another",
    )
    asked: list[str] = []

    def secret(label: str) -> str:
        asked.append(label)
        return "" if label.startswith("API key") else "typed"

    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_secret", secret)
    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", lambda _: True)
    tried: list[QbitConfig] = []
    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", tried.append
    )

    result = CliRunner().invoke(app, arguments)

    assert result.exit_code == 0
    _assert_shows_no_secret(result)
    return (
        " ".join((result.stdout + result.stderr).split()),
        "Password" in asked,
        [loaded.password for loaded in tried],
    )


def _commanded(line, instance=None, **more):
    """The lines of a user file whose password comes from the command."""
    prefix = f"QBIT_{instance.upper()}_" if instance else "QBIT_"
    login = {"HOST": HOST, "USER": USER, **more, "PASSWORD_COMMAND": line}
    lines = {f"{prefix}{name}": value for name, value in login.items()}
    return {**lines, **({"QBIT_INSTANCES": instance} if instance else {})}


@pytest.mark.parametrize("code", [0, 3])
@pytest.mark.parametrize("instance", [None, "nas"])
def test_init_neither_asks_nor_writes_a_password_a_command_gives(
    tmp_path, command, monkeypatch, instance, code
):
    user_file = _user_file(
        tmp_path, **_commanded(command.line(code=code), instance)
    )

    said, asked, tried = _init_as_another_user(monkeypatch, instance)

    assert not asked
    assert len(command.runs) == 1
    assert tried == [SECRET] * (code == 0)
    prefix = "QBIT_NAS_" if instance else "QBIT_"
    written = user_file.read_text()
    assert f'{prefix}USER="another"' in written
    assert f"{prefix}PASSWORD_COMMAND=" in written
    assert f"{prefix}PASSWORD=" not in written
    assert f"{prefix}PASSWORD_COMMAND" in said
    assert "password saved in this file" not in said
    assert "line was removed" not in said
    assert ("exited with code 3" in said) is (code == 3)


@pytest.mark.parametrize("instance", [None, "nas"])
def test_init_runs_the_command_as_it_reads_once_saved(
    tmp_path, command, monkeypatch, instance
):
    """The password of the user before would count as a refused login."""
    user = "${QBIT_NAS_USER}" if instance else "${QBIT_USER}"
    _user_file(tmp_path, **_commanded(f"{command.line()} {user}", instance))

    _, _, tried = _init_as_another_user(monkeypatch, instance)

    assert tried == [SECRET]
    assert ["'another'" in run for run in command.runs] == [True]


@pytest.mark.parametrize("instance", [None, "nas"])
def test_init_says_a_password_beside_the_command_is_removed(
    tmp_path, command, monkeypatch, instance
):
    user_file = _user_file(
        tmp_path, **_commanded(command.line(), instance, PASSWORD="typed")
    )

    said, _, _ = _init_as_another_user(monkeypatch, instance)

    name = "QBIT_NAS_PASSWORD" if instance else "QBIT_PASSWORD"
    assert f"{name}=" not in user_file.read_text()
    assert f"The {name} line was removed" in said


def test_init_asks_no_password_when_the_shell_exports_the_command(
    tmp_path, command, monkeypatch
):
    user_file = _user_file(tmp_path, **_login())
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", command.line())

    said, asked, tried = _init_as_another_user(monkeypatch)

    assert not asked
    assert tried == [SECRET]
    assert "QBIT_PASSWORD" not in user_file.read_text()
    assert "QBIT_PASSWORD_COMMAND, exported by this shell," in said


def test_init_asks_the_password_when_the_shell_turns_the_command_off(
    tmp_path, command, monkeypatch
):
    user_file = _user_file(tmp_path, **_commanded(command.line()))
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", "")

    _, asked, tried = _init_as_another_user(monkeypatch)

    assert asked
    assert tried == ["typed"]
    assert command.runs == []
    assert "QBIT_PASSWORD=" in user_file.read_text()


@pytest.mark.parametrize(
    ("named", "commanded", "answered"),
    [
        (True, True, OTHER_HOST),
        (False, True, HOST),
        (False, False, HOST),
    ],
    ids=["other", "unnamed", "no-command"],
)
def test_init_writes_the_typed_password_and_runs_nothing(
    tmp_path, command, monkeypatch, named, commanded, answered
):
    lines = _login(QBIT_PASSWORD_COMMAND=command.line())
    if not commanded:
        del lines["QBIT_PASSWORD_COMMAND"]
    if not named:
        del lines["QBIT_HOST"]
    user_file = _user_file(tmp_path, **lines)
    make_interactive(monkeypatch)
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_line",
        lambda label, **_: answered if label == "Host" else USER,
    )
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_secret",
        lambda label: "" if label.startswith("API key") else "typed",
    )
    tried: list[QbitConfig] = []
    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", tried.append
    )

    result = CliRunner().invoke(app, ["init", "--force"])

    assert result.exit_code == 0
    assert command.runs == []
    assert [loaded.password for loaded in tried] == ["typed"]
    written = user_file.read_text()
    assert "typed" in written
    assert SECRET not in written
    assert "QBIT_PASSWORD_COMMAND" not in written
    said = " ".join((result.stdout + result.stderr).split())
    assert "wins over the password saved in this file" not in said
    removed = commanded and not named
    assert (config.COMMAND_REMOVED_WARNING in said) is removed


@pytest.mark.parametrize(
    ("shell", "said"),
    [
        ({}, ["{file}"]),
        ({"QBIT_PASSWORD_COMMAND": "true"}, ["this shell"]),
        ({"QBIT_PASSWORD": "exported"}, ["exported in this shell"]),
        ({"QBIT_API_KEY": "qbt_" + "a" * 28}, ["exported in this shell"]),
    ],
    ids=["file", "shell", "password", "api-key"],
)
def test_a_saved_password_that_a_command_overrides_is_said(
    tmp_path, command, monkeypatch, shell, said
):
    user_file = _user_file(
        tmp_path,
        **_login(QBIT_PASSWORD="typed", QBIT_PASSWORD_COMMAND=command.line()),
    )
    for name, value in shell.items():
        monkeypatch.setenv(name, value)

    sources = config.collect_masking_sources(user_file)

    assert len(sources) == len(said)
    for source, part in zip(sources, said, strict=True):
        assert part.format(file=user_file) in source.message
    assert command.runs == []


def test_a_saved_key_that_a_shell_command_overrides_is_said(
    tmp_path, command, monkeypatch
):
    user_file = _user_file(tmp_path, QBIT_HOST=HOST, QBIT_USER=USER)
    monkeypatch.setenv("QBIT_PASSWORD_COMMAND", command.line())
    make_interactive(monkeypatch)
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_line", lambda label, **_: HOST
    )
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_secret",
        lambda label: "qbt_" + "a" * 28 if label.startswith("API key") else "",
    )
    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client",
        lambda config: None,
    )

    result = CliRunner().invoke(app, ["init", "--force"])

    assert result.exit_code == 0
    assert command.runs == []
    assert "QBIT_API_KEY" in user_file.read_text()
    said = " ".join((result.stdout + result.stderr).split())
    assert "QBIT_PASSWORD_COMMAND is set in this shell" in said
    assert "API key saved in this file" in said
    assert "password saved" not in said


def test_the_command_of_another_named_file_is_not_said_of_the_saved_one(
    tmp_path, command, monkeypatch
):
    user_file = _user_file(tmp_path, **_login(QBIT_PASSWORD="typed"))
    named = _write(
        tmp_path / "named.env",
        **_login(QBIT_PASSWORD_COMMAND=command.line()),
    )
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(named))

    sources = config.collect_masking_sources(user_file)

    assert [source.variable for source in sources] == ["QBIT_OPS_ENV_FILE"]
    assert command.runs == []


def test_an_empty_command_line_of_a_folder_refuses_nothing(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    _folder_file(tmp_path, QBIT_PASSWORD_COMMAND="")

    assert _password() == SECRET


# --- one password per command and per instance ----------------------------


@pytest.mark.parametrize(
    ("other_host", "other_user"),
    [(OTHER_HOST, USER), (HOST, "someone-else")],
    ids=["instance", "user"],
)
def test_a_password_read_for_one_login_serves_no_other(
    tmp_path, monkeypatch, other_host, other_user
):
    store = tmp_path / "store"
    script = tmp_path / "read-store"
    script.write_text(
        f"#!{sys.executable}\nprint(open({str(store)!r}).read())\n"
    )
    script.chmod(0o755)
    first, second = (
        _write(
            tmp_path / f"{name}.env",
            QBIT_HOST=host,
            QBIT_USER=user,
            QBIT_PASSWORD_COMMAND=str(script),
        )
        for name, host, user in (
            ("first", HOST, USER),
            ("second", other_host, other_user),
        )
    )

    store.write_text("PASSWORD-OF-FIRST")
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(first))
    assert _password() == "PASSWORD-OF-FIRST"
    store.write_text("PASSWORD-OF-SECOND")
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(second))

    assert _password() == "PASSWORD-OF-SECOND"


class _ForgottenAtOnce(dict):
    """The failures kept are forgotten right after each access, as another
    thread may do."""

    def __contains__(self, key):
        found = super().__contains__(key)
        config.forget_failed_password_commands()
        return found

    def get(self, key, default=None):
        found = super().get(key, default)
        config.forget_failed_password_commands()
        return found

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        config.forget_failed_password_commands()


def test_a_failure_forgotten_while_it_is_read_is_still_said(
    tmp_path, command, monkeypatch
):
    monkeypatch.setattr(config, "_command_runs", _ForgottenAtOnce())
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(code=1)))

    for _ in range(2):
        with pytest.raises(PasswordCommandError):
            _password()

    assert len(command.runs) == 2


def test_forgetting_the_failures_keeps_the_passwords_read(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))

    assert _password() == SECRET
    config.forget_failed_password_commands()

    assert _password() == SECRET
    assert len(command.runs) == 1


# --- a command that never ends, or never stops printing -------------------


def _sleeper(folder: Path) -> tuple[str, Path]:
    """A command that answers nothing for a while, and the file it writes
    its process id to. It ends by itself: no test has to kill it."""
    folder.mkdir(exist_ok=True)
    script = folder / "wait"
    pid = folder / "pid"
    script.write_text(
        f"#!{sys.executable}\n"
        "import os, time\n"
        f"open({str(pid)!r}, 'w').write(str(os.getpid()) + '\\n')\n"
        "time.sleep(20)\n"
    )
    script.chmod(0o755)
    return str(script), pid


def _started(pid: Path) -> int:
    deadline = time.monotonic() + 10
    while not (pid.exists() and pid.read_text().endswith("\n")):
        assert time.monotonic() < deadline, "the command never started"
        time.sleep(0.05)
    return int(pid.read_text())


def _alive(number: int) -> bool:
    try:
        os.kill(number, 0)
    except ProcessLookupError:
        return False
    return True


def _assert_gone(number: int) -> None:
    deadline = time.monotonic() + 5
    while _alive(number):
        assert time.monotonic() < deadline, "the command is still running"
        time.sleep(0.05)


def _qbit_ops(*arguments: str) -> list[str]:
    return [str(Path(sys.executable).parent / "qbit-ops"), *arguments]


@pytest.mark.parametrize("output_format", ["bar", "waybar", "xbar"])
def test_a_bar_leaves_no_command_running(tmp_path, output_format):
    line, pid = _sleeper(tmp_path / "bin")
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))

    done = subprocess.run(
        _qbit_ops("status", "--format", output_format),
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert done.returncode == 0
    _assert_gone(_started(pid))


def test_ctrl_c_leaves_no_command_running(tmp_path):
    line, pid = _sleeper(tmp_path / "bin")
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))

    with subprocess.Popen(
        _qbit_ops("torrents", "list"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # A test run in the background may ignore the signal.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    ) as process:
        number = _started(pid)
        process.send_signal(signal.SIGINT)
        process.wait(timeout=10)

    _assert_gone(number)


def _recorded(monkeypatch) -> list[subprocess.Popen]:
    started: list[subprocess.Popen] = []
    real = subprocess.Popen

    def recorded(*args, **options):
        started.append(real(*args, **options))
        return started[-1]

    monkeypatch.setattr(config.subprocess, "Popen", recorded)
    return started


_MCP_CALL = [
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    },
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "library_summary", "arguments": {}},
    },
]


def test_sigterm_on_the_mcp_server_leaves_no_command_running(tmp_path):
    line, pid = _sleeper(tmp_path / "bin")
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))

    with subprocess.Popen(
        [str(Path(sys.executable).parent / "qbit-ops-mcp")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as process:
        assert process.stdin is not None
        process.stdin.writelines(json.dumps(sent) + "\n" for sent in _MCP_CALL)
        process.stdin.flush()
        number = _started(pid)
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=10)

    assert process.returncode == -signal.SIGTERM
    _assert_gone(number)


_KILL_SENDS_SIGTERM = """\
import signal
import subprocess

from qbit_ops.mcp.server import main

kill = subprocess.Popen.kill


def kill_then_signal(process):
    kill(process)
    signal.raise_signal(signal.SIGTERM)


subprocess.Popen.kill = kill_then_signal
main()
"""


def test_a_second_sigterm_does_not_hang_the_mcp_server(tmp_path):
    line, pid = _sleeper(tmp_path / "bin")
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=line))
    server = tmp_path / "server.py"
    server.write_text(_KILL_SENDS_SIGTERM)

    with subprocess.Popen(
        [sys.executable, str(server)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as process:
        try:
            assert process.stdin is not None
            process.stdin.writelines(
                json.dumps(sent) + "\n" for sent in _MCP_CALL
            )
            process.stdin.flush()
            number = _started(pid)
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=10)
        finally:
            process.kill()  # a hung server outlives its closed input

    assert process.returncode == -signal.SIGTERM
    _assert_gone(number)


def _refused_kill(*_) -> None:
    raise PermissionError


def _ignored_kill(*_) -> None:
    """A kill that changes nothing, as on a process the system holds."""


@pytest.mark.parametrize(
    "kill", [_refused_kill, _ignored_kill], ids=["refused", "ignored"]
)
def test_a_command_that_cannot_be_killed_still_times_out(
    tmp_path, monkeypatch, kill
):
    monkeypatch.setattr(config, "_COMMAND_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(config, "_KILL_WAIT_SECONDS", 0.2)
    real_kill = subprocess.Popen.kill
    monkeypatch.setattr(subprocess.Popen, "kill", kill)
    started = _recorded(monkeypatch)
    line, _ = _sleeper(tmp_path / "bin")
    begun = time.monotonic()

    try:
        with pytest.raises(ConfigError, match="did not finish"):
            config._run_password_command(line)
        assert time.monotonic() - begun < 10
        assert config._running == {}
    finally:
        for process in started:
            real_kill(process)
            process.wait()


def test_a_refused_kill_stops_neither_the_other_commands_nor_the_wait(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "_KILL_WAIT_SECONDS", 0.2)
    started = _recorded(monkeypatch)

    # Two threads past `with_password`, which runs one command at a time.
    with ThreadPoolExecutor(2) as pool:
        runs, numbers = [], []
        try:
            for name in ("first", "second"):
                line, pid = _sleeper(tmp_path / name)
                runs.append(pool.submit(config._run_password_command, line))
                numbers.append(_started(pid))
            monkeypatch.setattr(started[0], "kill", _refused_kill)

            config.stop_password_commands()

            for run in runs:
                with pytest.raises(ConfigError, match="qbit-ops is quitting"):
                    run.result(timeout=5)
            _assert_gone(numbers[1])
        finally:
            for process in started:
                type(process).kill(process)


def test_a_command_that_closes_its_output_is_still_bounded(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "_COMMAND_TIMEOUT_SECONDS", 1)
    started = _recorded(monkeypatch)
    script = tmp_path / "silent"
    script.write_text(
        f"#!{sys.executable}\nimport os, time\nos.close(1)\ntime.sleep(20)\n"
    )
    script.chmod(0o755)
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=str(script)))

    with pytest.raises(ConfigError, match="did not finish"):
        _password()

    assert started[0].returncode is not None


def test_no_command_is_started_once_qbit_ops_is_quitting(tmp_path, command):
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line()))
    config.stop_password_commands()

    with pytest.raises(ConfigError, match="was not run"):
        _password()

    assert command.runs == []


@pytest.mark.parametrize(
    "printing",
    [
        "os.write(1, b'x' * (64 * 1024 + 1))",
        "while True:\n    os.write(1, b'x' * 4096)",
    ],
    ids=["once", "forever"],
)
def test_a_command_that_prints_too_much_is_stopped(
    tmp_path, monkeypatch, printing
):
    monkeypatch.setattr(config, "_COMMAND_TIMEOUT_SECONDS", 3)
    started = _recorded(monkeypatch)
    script = tmp_path / "flood"
    script.write_text(f"#!{sys.executable}\nimport os\n{printing}\n")
    script.chmod(0o755)
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=str(script)))

    with pytest.raises(ConfigError, match="printed more than 64 KiB") as error:
        _password()

    assert "xxxx" not in str(error.value)
    assert started[0].returncode is not None


def test_a_password_of_64_kib_is_still_read(tmp_path, command):
    _user_file(
        tmp_path,
        **_login(QBIT_PASSWORD_COMMAND=command.line(b"x" * (64 * 1024))),
    )

    assert _password() == "x" * (64 * 1024)


def test_a_program_found_but_not_executable_is_named(tmp_path):
    script = tmp_path / "plain-file"
    script.write_text("")
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=str(script)))

    with pytest.raises(ConfigError, match="could not be run") as error:
        _password()

    assert str(script) in str(error.value)


# --- under Windows, played here by its `os.name` --------------------------


def _as_windows(monkeypatch) -> None:
    monkeypatch.setattr(
        config, "os", SimpleNamespace(**{**vars(os), "name": "nt"})
    )


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("/bin/sh -c x", "give an absolute path"),
        ("true", "was not found on PATH"),
    ],
    ids=["program", "path-entry"],
)
def test_windows_takes_no_folder_without_a_drive(monkeypatch, line, said):
    _as_windows(monkeypatch)
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}/bin")
    for name, value in _login(QBIT_PASSWORD_COMMAND=line).items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=said):
        _password()


def _windows_run(monkeypatch, program: str, argument: str):
    """The error of a command whose program is `program`, and what it would
    have started; nothing is."""
    _as_windows(monkeypatch)
    monkeypatch.setattr(config, "_find_program", lambda _: program)
    started: list[list[str]] = []

    def refused(arguments, **_):
        started.append(arguments)
        raise OSError

    monkeypatch.setattr(config.subprocess, "Popen", refused)
    line = f"bw get '{argument}'"
    for name, value in _login(QBIT_PASSWORD_COMMAND=line).items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as error:
        _password()
    return str(error.value), started


@pytest.mark.parametrize(
    "program",
    [
        r"C:\tools\bw.cmd",
        r"C:\tools\BW.BAT",
        "C:\\tools\\bw.cmd. ",
        "C:\\tools\\bw.cmd\\. ",
        "C:/tools/bw.cmd/.",
        r"C:\tools\bw.cmd\x\..",
        "C:\\tools\\bw.cmd\\x\\.. ",
        r"C:\tools\bw.cmd\x\...\..",
    ],
)
@pytest.mark.parametrize(
    "argument",
    ["a&b", "a|b", "a<b", "a>b", "a^b", "%PATH%", "a!b", 'a"b', "a\nb"],
    ids=repr,
)
def test_windows_gives_a_batch_file_nothing_it_would_read_again(
    monkeypatch, program, argument
):
    said, started = _windows_run(monkeypatch, program, argument)

    assert started == []
    assert "batch file" in said
    assert argument not in said


@pytest.mark.parametrize("program", [r"C:\a&b\bw.cmd", r"C:\100%\bw.bat"])
def test_windows_runs_no_batch_file_whose_path_it_would_read_again(
    monkeypatch, program
):
    said, started = _windows_run(monkeypatch, program, "plain")

    assert started == []
    assert "batch file" in said


def test_windows_quotes_no_unfound_word_it_refuses_as_a_batch_file(
    monkeypatch,
):
    """A whole line between quotes is one word, which may hold a secret."""
    _as_windows(monkeypatch)
    line = '"C:/V/v.exe read --token UNMISTAKABLE&ARGUMENT C:/V/hook.cmd"'
    for name, value in _login(QBIT_PASSWORD_COMMAND=line).items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match="is a batch file") as error:
        _password()

    assert "its program is a batch file" in str(error.value)
    assert "UNMISTAKABLE" not in str(error.value)


def test_windows_names_the_batch_file_it_found(tmp_path, monkeypatch):
    script = tmp_path / "bw.cmd"
    script.write_text("")

    said, _ = _windows_run(monkeypatch, str(script), "a&b")

    assert "bw is a batch file" in said


@pytest.mark.parametrize(
    ("program", "argument"),
    [
        (r"C:\tools\bw.cmd", "a b"),
        (r"C:\tools\bw.exe", "a&b"),
        (r"C:\a&b\bw.exe", "a b"),
    ],
    ids=["batch-plain", "program", "program-path"],
)
def test_windows_starts_every_other_command(monkeypatch, program, argument):
    _, started = _windows_run(monkeypatch, program, argument)

    assert started == [[program, "get", argument]]


# --- a failure that is kept, and the way out of it ------------------------


def test_the_mcp_server_says_to_restart_after_a_failed_command(
    tmp_path, command, monkeypatch, connections
):
    monkeypatch.setattr(server, "_cached_client", None)
    monkeypatch.setattr(server, "_refused_login", None)
    _user_file(tmp_path, **_login(QBIT_PASSWORD_COMMAND=command.line(code=1)))

    failed, said, _ = _ask("library_summary", {})
    command.line()  # the password manager answers now
    failed_again, said_again, _ = _ask("library_summary", {})

    assert failed and failed_again
    assert said == said_again
    assert "QBIT_PASSWORD_COMMAND" in said
    assert "restart this server" in said
    assert str(tmp_path) not in said
    assert ARGUMENT not in said
    assert len(command.runs) == 1
    assert connections == []

    config._forget_project_env_history()  # what a restart does
    _ask("library_summary", {})

    assert len(command.runs) == 2
    assert connections[0].password == SECRET

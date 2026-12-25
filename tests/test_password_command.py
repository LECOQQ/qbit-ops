"""`QBIT_PASSWORD_COMMAND`: where it may come from, and what runs it.

The command of these tests is a script written in a temporary folder; each
run of it leaves a line in a trace file.
"""

import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from qbit_core.config import QbitConfig
from qbit_ops import app_services, config
from qbit_ops.config import (
    ConfigError,
    load_qbit_config,
    with_password,
)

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
    config.load_small_caps_titles_preference()
    config.collect_masking_sources(config.get_user_env_file())
    with config.settings_for_a_try(HOST):
        pass

    assert command.runs == []
    assert (loaded.host, loaded.username, loaded.password) == (HOST, USER, "")
    assert SECRET not in repr(loaded)
    assert ARGUMENT not in repr(loaded)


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
    tmp_path, command, options, said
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
        (f"TOKEN={ARGUMENT} fetch", "variable assignment"),
        (f"fetch '{ARGUMENT}", "cannot be split"),
        ("''", "names no program"),
    ],
    ids=[
        "bare",
        "absolute",
        "quoted",
        "quoted-absolute",
        "dot",
        "relative",
        "assignment",
        "quote",
        "nothing",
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

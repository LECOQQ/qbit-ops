"""The configuration, as the shell and the env files add up to it.

Loading, `doctor` and `init` read one resolution. Each scenario below
checks what they say in one go -- the connection loaded, the file `doctor`
names, what `init` says masks the file it writes, the connection names left
unread -- and that a second pass says the same. A pass after the world
changed must equal a first pass in a process that starts from the changed
world.
"""

import contextlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from qbit_ops import config as config_module
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    ConfigError,
    _forget_project_env_history,
    collect_masking_sources,
    describe_connection_config_source,
    get_user_env_file,
    load_qbit_config,
    load_small_caps_titles_preference,
    take_ignored_connection_variables,
)

REPOSITORY = Path(__file__).resolve().parent.parent
ALL_THREE = "QBIT_HOST, QBIT_USER, QBIT_PASSWORD"
CONNECTION = ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
UNSET_NAMES = (*CONNECTION, APP_ENV_FILE_VARIABLE, "XDG_CONFIG_HOME")


@pytest.fixture(autouse=True)
def _start_from_a_clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _forget_project_env_history()
    for name in UNSET_NAMES:
        monkeypatch.delenv(name, raising=False)


def _file(prefix: str) -> str:
    return (
        f"QBIT_HOST=http://{prefix}-host:1\n"
        f"QBIT_USER={prefix}-user\n"
        f"QBIT_PASSWORD={prefix}-pass\n"
    )


PROJECT = _file("project")
USER = _file("user")
NAMED = _file("named")
HOST_ONLY = "QBIT_HOST=http://project-host:1\n"
EMPTY_PASSWORD = "QBIT_PASSWORD=\n"
ONE = {"QBIT_USER": "shell-user"}
OTHER_HOST = {"QBIT_HOST": "http://shell-host:1"}
USER_HOST_LINE = "QBIT_HOST=http://user-host:1\n"
KEY_FILE = USER_HOST_LINE + "QBIT_API_KEY=qbt_user\n"
ALL = {
    "QBIT_HOST": "http://shell-host:1",
    "QBIT_USER": "shell-user",
    "QBIT_PASSWORD": "shell-pass",
}


@dataclass(frozen=True)
class World:
    """What a process starts from: its shell and the files around it."""

    shell: dict[str, str] = field(default_factory=dict)
    project: str | None = None
    user: str | None = None
    named: str | None = None  # a file the shell names, or none


def _observe(tmp_path: Path) -> dict[str, object]:
    """What this process says now, in terms a table can spell out."""
    try:
        config = load_qbit_config()
        loaded: object = [config.host, config.username, config.password]
    except ConfigError as error:
        missing = str(error).split(": ", 1)[1].split(". ")[0]
        loaded = f"missing {missing}"
    labels = {
        tmp_path / "project" / ".env": "project",
        get_user_env_file(): "user",
        tmp_path / "named.env": "named",
    }
    source = describe_connection_config_source()
    masking = [
        f"{found.variable}:{found.kind.value}"
        for found in collect_masking_sources(get_user_env_file())
    ]
    return json.loads(
        json.dumps(
            {
                "loaded": loaded,
                "source": labels.get(source) if source else None,
                "masking": masking,
                "ignored": [
                    name
                    for name in CONNECTION
                    if name in config_module._ignored_from_project
                ],
            }
        )
    )


def _arrange(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    shell_before: dict[str, str],
) -> dict[str, str]:
    """Make the files and the shell what `world` says, from where the
    previous `world` left them; what the code put in the environment stays."""
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    user_file = tmp_path / "config" / "qbit-ops" / ".env"
    user_file.parent.mkdir(parents=True, exist_ok=True)
    named = tmp_path / "named.env"
    for path, text in (
        (project / ".env", world.project),
        (user_file, world.user),
        (named, world.named),
    ):
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text, encoding="utf-8")
    shell = dict(world.shell)
    if world.named is not None:
        shell[APP_ENV_FILE_VARIABLE] = str(named)
    for name in shell_before.keys() - shell.keys():
        monkeypatch.delenv(name, raising=False)
    for name, value in shell.items():
        monkeypatch.setenv(name, value.replace("{tmp}", str(tmp_path)))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.chdir(project)
    return shell


def _observe_in_a_fresh_process(tmp_path: Path, world: World) -> object:
    """A first pass of a new process, which starts from `world` alone."""
    shell = dict(world.shell)
    if world.named is not None:
        shell[APP_ENV_FILE_VARIABLE] = str(tmp_path / "named.env")
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join(
            (str(REPOSITORY), str(REPOSITORY / "src"))
        ),
        **shell,
    }
    script = (
        "import json, sys; from pathlib import Path\n"
        "from tests.test_config_resolution import _observe\n"
        "print(json.dumps(_observe(Path(sys.argv[1]))))"
    )
    run = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=tmp_path / "project",
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(run.stdout)


def _expected(
    loaded: object,
    source: str | None,
    masking: list[str],
    ignored: list[str] | None = None,
) -> dict[str, object]:
    return {
        "loaded": loaded,
        "source": source,
        "masking": masking,
        "ignored": ignored or [],
    }


PROJECT_VALUES = ["http://project-host:1", "project-user", "project-pass"]
USER_VALUES = ["http://user-host:1", "user-user", "user-pass"]
NAMED_VALUES = ["http://named-host:1", "named-user", "named-pass"]
SHELL_VALUES = ["http://shell-host:1", "shell-user", "shell-pass"]
PROJECT_MASKS = [f"{name}:project_env_file" for name in CONNECTION]
SHELL_MASKS = [f"{name}:environment" for name in CONNECTION]
EXPLICIT = f"{APP_ENV_FILE_VARIABLE}:explicit_env_file"

SCENARIOS = {
    "nothing anywhere": (
        World(),
        _expected(f"missing {ALL_THREE}", None, []),
    ),
    "user file alone": (
        World(user=USER),
        _expected(USER_VALUES, "user", []),
    ),
    "complete project file beats the user file": (
        World(project=PROJECT, user=USER),
        _expected(PROJECT_VALUES, "project", PROJECT_MASKS),
    ),
    "a project file with one variable keeps the whole claim": (
        World(project=HOST_ONLY, user=USER),
        _expected(
            "missing QBIT_USER, QBIT_PASSWORD",
            "project",
            ["QBIT_HOST:project_env_file"],
        ),
    ),
    "an empty password in the project file masks nothing": (
        World(project=EMPTY_PASSWORD, user=USER),
        _expected(USER_VALUES, "user", []),
    ),
    "an empty password in the project file, no user file": (
        World(project=EMPTY_PASSWORD),
        _expected(f"missing {ALL_THREE}", None, []),
    ),
    "one exported variable shuts the project file out": (
        World(shell=ONE, project=PROJECT, user=USER),
        _expected(
            ["http://user-host:1", "shell-user", "user-pass"],
            "user",
            ["QBIT_USER:environment"],
            list(CONNECTION),
        ),
    ),
    "one exported variable, no user file": (
        World(shell=ONE, project=PROJECT),
        _expected(
            "missing QBIT_HOST, QBIT_PASSWORD",
            None,
            ["QBIT_USER:environment"],
            list(CONNECTION),
        ),
    ),
    "three exported variables, two complete files": (
        World(shell=ALL, project=PROJECT, user=USER),
        _expected(SHELL_VALUES, None, SHELL_MASKS, list(CONNECTION)),
    ),
    "three exported variables, a user file": (
        World(shell=ALL, user=USER),
        _expected(SHELL_VALUES, None, SHELL_MASKS),
    ),
    "three exported variables, a project file with a host": (
        World(shell=ALL, project=HOST_ONLY, user=USER),
        _expected(SHELL_VALUES, None, SHELL_MASKS, ["QBIT_HOST"]),
    ),
    "three exported variables, a project file with an empty password": (
        World(shell=ALL, project=EMPTY_PASSWORD),
        _expected(SHELL_VALUES, None, SHELL_MASKS, ["QBIT_PASSWORD"]),
    ),
    "an empty export does not shut the project file out": (
        World(shell={"QBIT_USER": ""}, project=PROJECT, user=USER),
        _expected(
            "missing QBIT_USER",
            "project",
            [
                "QBIT_USER:environment",
                "QBIT_HOST:project_env_file",
                "QBIT_PASSWORD:project_env_file",
            ],
        ),
    ),
    "an empty export keeps the user file's value out": (
        World(shell={"QBIT_PASSWORD": ""}, user=USER),
        _expected(
            "missing QBIT_PASSWORD", "user", ["QBIT_PASSWORD:environment"]
        ),
    ),
    "a named file beats both files": (
        World(project=PROJECT, user=USER, named=NAMED),
        _expected(NAMED_VALUES, "named", [EXPLICIT]),
    ),
    "three exported variables beat the named file": (
        World(shell=ALL, project=PROJECT, user=USER, named=NAMED),
        _expected(SHELL_VALUES, None, [EXPLICIT, *SHELL_MASKS]),
    ),
    "the named file completes an exported variable": (
        World(shell=ONE, project=HOST_ONLY, user=USER, named=NAMED),
        _expected(
            ["http://named-host:1", "shell-user", "named-pass"],
            "named",
            [EXPLICIT, "QBIT_USER:environment"],
        ),
    ),
    "a named file that does not exist": (
        World(
            shell={APP_ENV_FILE_VARIABLE: "{tmp}/nowhere.env"},
            project=PROJECT,
            user=USER,
        ),
        _expected(f"missing {ALL_THREE}", None, [EXPLICIT]),
    ),
    "an exported host of another instance leaves the user file's login": (
        World(shell=OTHER_HOST, user=USER),
        _expected(
            "missing QBIT_USER, QBIT_PASSWORD",
            None,
            ["QBIT_HOST:environment"],
        ),
    ),
    "another instance and an exported user": (
        World(shell={**OTHER_HOST, **ONE}, user=USER),
        _expected(
            "missing QBIT_PASSWORD",
            None,
            ["QBIT_HOST:environment", "QBIT_USER:environment"],
        ),
    ),
    "another instance and an exported password": (
        World(shell={**OTHER_HOST, "QBIT_PASSWORD": "shell-pass"}, user=USER),
        _expected(
            "missing QBIT_USER",
            None,
            ["QBIT_HOST:environment", "QBIT_PASSWORD:environment"],
        ),
    ),
    "another instance and an exported key": (
        World(shell={**OTHER_HOST, "QBIT_API_KEY": "qbt_shell"}, user=USER),
        _expected(
            ["http://shell-host:1", "", ""],
            None,
            ["QBIT_HOST:environment", "QBIT_API_KEY:environment"],
        ),
    ),
    "another instance leaves the user file's key": (
        World(shell=OTHER_HOST, user=KEY_FILE),
        _expected(
            f"missing {ALL_THREE.removeprefix('QBIT_HOST, ')}",
            None,
            ["QBIT_HOST:environment"],
        ),
    ),
    "another instance leaves the named file's login": (
        World(shell=OTHER_HOST, user=USER, named=NAMED),
        _expected(
            "missing QBIT_USER, QBIT_PASSWORD",
            None,
            [EXPLICIT, "QBIT_HOST:environment"],
        ),
    ),
    "another instance than the user file, and a project file": (
        World(
            shell={"QBIT_HOST": "http://project-host:1"},
            project=PROJECT,
            user=USER,
        ),
        _expected(
            "missing QBIT_USER, QBIT_PASSWORD",
            None,
            ["QBIT_HOST:environment"],
            list(CONNECTION),
        ),
    ),
    "the user file's instance, spelled otherwise": (
        World(shell={"QBIT_HOST": "HTTP://USER-HOST:1/"}, user=USER),
        _expected(
            ["HTTP://USER-HOST:1/", "user-user", "user-pass"],
            "user",
            ["QBIT_HOST:environment"],
        ),
    ),
    "a user file without a host names no other instance": (
        World(shell=OTHER_HOST, user=USER.replace(USER_HOST_LINE, "")),
        _expected(
            ["http://shell-host:1", "user-user", "user-pass"],
            "user",
            ["QBIT_HOST:environment"],
        ),
    ),
    "an empty exported host names no instance": (
        World(shell={"QBIT_HOST": ""}, user=USER),
        _expected(
            "missing QBIT_HOST", "user", ["QBIT_HOST:environment"]
        ),
    ),
}


@pytest.mark.parametrize(
    ("world", "expected"), SCENARIOS.values(), ids=SCENARIOS.keys()
)
def test_each_pass_says_what_a_first_pass_says(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    world: World,
    expected: dict[str, object],
) -> None:
    _arrange(tmp_path, monkeypatch, world, {})

    first = _observe(tmp_path)
    warned = take_ignored_connection_variables()
    second = _observe(tmp_path)

    assert first == expected
    assert second == expected
    assert list(warned) == expected["ignored"]


CHANGES = {
    "the shell completes what the project file started": (
        World(project=HOST_ONLY),
        World(
            shell={"QBIT_USER": "shell-user", "QBIT_PASSWORD": "shell-pass"},
            project=HOST_ONLY,
        ),
        "missing QBIT_HOST",
    ),
    "the shell completes a project file whose password is empty": (
        World(project=PROJECT.replace("project-pass", "")),
        World(shell=ALL, project=PROJECT),
        SHELL_VALUES,
    ),
    "the project file goes away after a first pass": (
        World(project=HOST_ONLY, user=USER),
        World(user=USER),
        USER_VALUES,
    ),
    "the project file changes": (
        World(project=PROJECT, user=USER),
        World(project=HOST_ONLY, user=USER),
        "missing QBIT_USER, QBIT_PASSWORD",
    ),
    "the user file is rewritten": (
        World(user=USER),
        World(user=_file("other")),
        ["http://other-host:1", "other-user", "other-pass"],
    ),
    "the shell exports everything after a first pass": (
        World(project=PROJECT, user=USER),
        World(shell=ALL, project=PROJECT, user=USER),
        SHELL_VALUES,
    ),
    "the shell stops exporting": (
        World(shell=ONE, project=PROJECT, user=USER),
        World(project=PROJECT, user=USER),
        PROJECT_VALUES,
    ),
}


@pytest.mark.parametrize(
    ("before", "after", "loaded"), CHANGES.values(), ids=CHANGES.keys()
)
def test_a_pass_after_a_change_says_what_a_fresh_process_says(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    before: World,
    after: World,
    loaded: object,
) -> None:
    shell = _arrange(tmp_path, monkeypatch, before, {})
    _observe(tmp_path)

    _arrange(tmp_path, monkeypatch, after, shell)
    second = _observe(tmp_path)

    fresh = _observe_in_a_fresh_process(tmp_path, after)
    assert second == fresh
    assert second["loaded"] == loaded


CAPS = "QBIT_OPS_SMALL_CAPS_TITLES"
ALIAS = "RESOLUTION_ALIAS"


def _unset(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Unset `names` now, and again after the test whatever put them back."""
    for name in names:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.mark.parametrize(
    "world",
    [
        World(project=PROJECT + f"{CAPS}=1\n"),
        World(user=USER + f"{CAPS}=1\n"),
        World(named=NAMED + f"{CAPS}=1\n"),
        World(shell=ONE, project=PROJECT + f"{CAPS}=1\n", user=USER),
    ],
    ids=["project", "user", "named", "project next to an export"],
)
def test_the_four_names_are_never_written_to_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    """For them `os.environ` is the shell's, whichever file supplies them."""
    _unset(monkeypatch, CAPS)
    _arrange(tmp_path, monkeypatch, world, {})
    names = (*CONNECTION, CAPS)
    before = {name: os.environ.get(name) for name in names}

    for _ in range(2):
        with contextlib.suppress(ConfigError):
            load_qbit_config()
        assert load_small_caps_titles_preference() is True

    assert {name: os.environ.get(name) for name in names} == before


def test_the_named_file_is_read_as_the_shell_outranks_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In interpolation the shell's variable wins over the file's own, for
    the connection values and for what stays in the environment."""
    _unset(monkeypatch, "HTTP_PROXY", "REQUESTS_CA_BUNDLE")
    named = (
        f"{ALIAS}=file.invalid\n"
        f"QBIT_HOST=https://${{{ALIAS}}}\nQBIT_USER=u\nQBIT_PASSWORD=p\n"
        f"HTTP_PROXY=http://${{{ALIAS}}}:8888\n"
        f"REQUESTS_CA_BUNDLE=/${{{ALIAS}}}/ca.pem\n"
    )
    world = World(shell={ALIAS: "shell.invalid"}, named=named)
    _arrange(tmp_path, monkeypatch, world, {})

    assert load_qbit_config().host == "https://shell.invalid"
    assert os.environ["HTTP_PROXY"] == "http://shell.invalid:8888"
    assert os.environ["REQUESTS_CA_BUNDLE"] == "/shell.invalid/ca.pem"


def test_the_named_file_is_not_read_when_dotenv_is_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arrange(
        tmp_path,
        monkeypatch,
        World(shell={"PYTHON_DOTENV_DISABLED": "1"}, named=NAMED),
        {},
    )

    with pytest.raises(ConfigError, match=ALL_THREE):
        load_qbit_config()


@pytest.mark.parametrize(
    "name",
    [
        APP_ENV_FILE_VARIABLE,
        "XDG_CONFIG_HOME",
        "HOME",
        "PYTHON_DOTENV_DISABLED",
    ],
)
def test_the_names_that_choose_the_file_come_from_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The file read, and whether it is read, do not depend on how many
    loads came before: a file cannot set the name that picks the file."""
    _arrange(tmp_path, monkeypatch, World(), {})
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if name == "HOME":
        # `HOME` is always set in a shell, which wins over any file: unset
        # it, with the home directory the system would give in its place.
        monkeypatch.delenv("HOME")
        monkeypatch.setattr(
            Path,
            "home",
            lambda: Path(os.environ.get("HOME", str(tmp_path / "home"))),
        )
    else:
        _unset(monkeypatch, name)
    other = tmp_path / "other"
    for config_home in (other, other / ".config"):
        (config_home / "qbit-ops").mkdir(parents=True)
        (config_home / "qbit-ops" / ".env").write_text(_file("other"), "utf-8")
    if name == "PYTHON_DOTENV_DISABLED":
        named = tmp_path / "named.env"
        named.write_text(NAMED + f"{name}=1\n", encoding="utf-8")
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
        expected = "http://named-host:1"
    else:
        value = other
        if name == APP_ENV_FILE_VARIABLE:
            value = other / "qbit-ops" / ".env"
        user_file = tmp_path / "home" / ".config" / "qbit-ops" / ".env"
        user_file.parent.mkdir(parents=True)
        user_file.write_text(USER + f"{name}={value}\n", encoding="utf-8")
        expected = "http://user-host:1"
    before = os.environ.get(name)

    first = load_qbit_config()
    second = load_qbit_config()

    assert first == second
    assert first.host == expected
    assert os.environ.get(name) == before


def test_the_user_file_does_not_interpolate_project_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A value of the project `.env` is not in the environment, so the
    user file cannot splice it in; the project's own setting still counts."""
    _unset(monkeypatch, CAPS, ALIAS)
    _arrange(
        tmp_path,
        monkeypatch,
        World(project=f"{CAPS}=1\n", user=USER + f"{ALIAS}=${{{CAPS}}}\n"),
        {},
    )

    load_qbit_config()

    assert os.environ[ALIAS] == ""
    assert load_small_caps_titles_preference() is True

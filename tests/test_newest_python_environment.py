"""The environments `make test-newest-python` writes to, without the network.

The usual one must come out of it as it went in, however Poetry was set up:
which environment `poetry install` writes to depends on
`virtualenvs.in-project`, on an earlier `poetry env use` and on an active
conda. Its own one must hold the interpreter asked for.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from check_doc_links import check as check_doc_links
from check_tool_versions import check as check_tool_versions

ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = ROOT / "Makefile"
NEWEST = ".venv-newest"

# The project has no dependency, so Poetry has nothing to download; it does
# have a package of its own, which shows where an install went.
_PYPROJECT = """\
[project]
name = "demo"
version = "0.1.0"
requires-python = ">=3.12"

[project.optional-dependencies]
tui = []
mcp = []

[tool.poetry]
packages = [{include = "demo", from = "src"}]

[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
"""

# Stands in for pytest: `python -m pytest` finds it in the project first.
_PYTEST = """\
import sys
from importlib.metadata import distributions

site = [path for path in sys.path if "site-packages" in path]
found = any(d.metadata["Name"] == "demo" for d in distributions(path=site))
with open("ran", "w") as log:
    log.write(f"{sys.prefix}\\n{found}\\n")
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _project(folder: Path) -> Path:
    project = folder / "project"
    _write(project / "src" / "demo" / "__init__.py", "")
    _write(project / "tests" / "test_x.py", "")
    _write(project / "pyproject.toml", _PYPROJECT)
    _write(project / "pytest.py", _PYTEST)
    shutil.copy(MAKEFILE, project / "Makefile")
    return project


def _isolated_env(folder: Path) -> dict[str, str]:
    """A Poetry with its own home, configuration and cache."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(
            ("CONDA_", "GIT_", "MAKE", "MFLAGS", "POETRY_", "PYTHON", "XDG_")
        )
        and name != "VIRTUAL_ENV"
    }
    for name in (
        "HOME",
        "POETRY_CACHE_DIR",
        "POETRY_CONFIG_DIR",
        "POETRY_DATA_DIR",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
    ):
        env[name] = str(folder / name.lower())
        Path(env[name]).mkdir()
    env["POETRY_KEYRING_ENABLED"] = "false"
    # Nothing here needs the network: a request would fail at once.
    env["http_proxy"] = env["https_proxy"] = "http://127.0.0.1:9"
    return env


def _run_target(
    project: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "make",
            "--no-print-directory",
            "test-newest-python",
            "TESTS=tests/test_x.py",
            f"PYTHON_NEWEST={sys.executable}",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _files(folder: Path) -> dict[str, int]:
    return {
        str(path.relative_to(folder)): path.lstat().st_mtime_ns
        for path in folder.rglob("*")
        if not path.is_dir() and "__pycache__" not in path.parts
    }


@pytest.mark.skipif(shutil.which("poetry") is None, reason="needs poetry")
@pytest.mark.parametrize(
    ("in_project", "env_use", "conda_base"),
    [
        # Unset, a `.venv/` that appears becomes the usual environment.
        pytest.param(None, False, False, id="unset"),
        pytest.param(None, True, False, id="unset-env-use"),
        pytest.param("true", True, False, id="true-env-use"),
        # After `env use`, or under conda's base, Poetry ignores VIRTUAL_ENV.
        pytest.param("false", True, False, id="false-env-use"),
        pytest.param("false", False, True, id="false-conda-base"),
        pytest.param("true", False, True, id="true-conda-base"),
    ],
)
def test_the_usual_environment_is_left_as_it_was(
    tmp_path: Path, in_project: str | None, env_use: bool, conda_base: bool
) -> None:
    project = _project(tmp_path)
    env = _isolated_env(tmp_path)

    def poetry(*arguments: str) -> str:
        done = subprocess.run(
            ["poetry", *arguments],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout.strip()

    if in_project:
        poetry("config", "virtualenvs.in-project", in_project)
    if env_use:
        poetry("env", "use", sys.executable)
    # `--no-root`: the demo package then shows up only if the target
    # installs it here.
    poetry("install", "--no-root", "--no-interaction")
    usual = poetry("env", "info", "--path")
    before = _files(Path(usual))

    extra = {"CONDA_DEFAULT_ENV": "base"} if conda_base else {}
    done = _run_target(project, {**env, **extra})

    assert done.returncode == 0, done.stdout + done.stderr
    assert poetry("env", "info", "--path") == usual
    assert _files(Path(usual)) == before
    # The tests ran in the target's own environment, and found the project.
    assert (project / "ran").read_text().splitlines() == [
        str(project / NEWEST),
        "True",
    ]


def test_the_interpreter_asked_for_replaces_the_one_left_behind(
    tmp_path: Path,
) -> None:
    """`python -m venv` keeps the `bin/python` of a folder that is there."""
    project = _project(tmp_path)
    stale = _write(
        project / NEWEST / "bin" / "python", "#!/bin/sh\necho stale >stale\n"
    )
    stale.chmod(0o755)
    poetry = _write(tmp_path / "bin" / "poetry", "#!/bin/sh\n")
    poetry.chmod(0o755)
    env = _isolated_env(tmp_path)
    env["PATH"] = f"{poetry.parent}{os.pathsep}{env['PATH']}"

    done = _run_target(project, env)

    assert done.returncode == 0, done.stdout + done.stderr
    assert not (project / "stale").exists()
    assert (project / "ran").read_text().splitlines()[0] == str(
        project / NEWEST
    )


def test_the_checks_do_not_read_the_newest_python_environment(
    tmp_path: Path,
) -> None:
    """It holds thousands of files that are not this repository's."""
    packages = tmp_path / NEWEST / "lib" / "site-packages" / "other"
    _write(packages / "Dockerfile", "FROM python:3.11-slim\n")
    _write(packages / "README.md", "[gone](nowhere.md)\n")
    _write(tmp_path / ".python-version", "3.15\n")

    assert check_tool_versions(tmp_path) == []
    assert check_doc_links(tmp_path) == []


def test_a_template_update_looks_for_no_conflict_in_it(tmp_path: Path) -> None:
    project = _project(tmp_path)
    env = _isolated_env(tmp_path)
    _write(project / ".gitignore", f"{NEWEST}/\n.copier-answers.yml\n")
    _write(project / ".copier-answers.yml", "")
    author = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for arguments in (
        ["init", "--quiet"],
        ["add", "."],
        [*author, "commit", "--quiet", "--message", "base"],
    ):
        subprocess.run(["git", *arguments], cwd=project, env=env, check=True)
    # Assembled, as in the Makefile, so that this file never matches.
    _write(project / NEWEST / "lib" / "a.txt", "<" * 7 + " before updating\n")

    done = subprocess.run(
        ["make", "--no-print-directory", "template-update", "COPIER=true"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stdout + done.stderr


def test_a_template_update_stops_without_its_answers_file(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    started = tmp_path / "copier-started"

    done = subprocess.run(
        ["make", "template-update", f"COPIER=touch {started} && true"],
        cwd=project,
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode != 0
    assert ".copier-answers.yml" in done.stderr
    assert not started.exists()


def test_clean_removes_it_and_keeps_the_usual_one(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "demo").mkdir()
    (project / "scripts").mkdir()
    _write(project / NEWEST / "pyvenv.cfg", "")
    usual = _write(project / ".venv" / "pyvenv.cfg", "")

    subprocess.run(
        ["make", "--no-print-directory", "clean"],
        cwd=project,
        env=_isolated_env(tmp_path),
        capture_output=True,
        check=True,
    )

    assert not (project / NEWEST).exists()
    assert usual.exists()


def test_git_ignores_the_newest_python_environment() -> None:
    done = subprocess.run(
        ["git", "check-ignore", "--quiet", f"{NEWEST}/pyvenv.cfg"],
        cwd=ROOT,
        check=False,
    )

    assert done.returncode == 0

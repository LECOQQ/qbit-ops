"""Lock the Makefile's categorised help contract and its local checks.

`make help` only lists targets carrying a `## <category>: ` tag, so an
untagged target is invisible rather than broken -- a failure mode no
other check would catch. These tests make the tag mandatory.

The rest runs `make`: what the local checks say they leave out, and which
tests the newest-Python target picks.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = ROOT / "Makefile"

CATEGORIES = ("dev", "qa", "use", "diag")

DOCUMENTED_TARGET = re.compile(
    r"^(?P<name>[a-zA-Z0-9_-]+):[^\n#]*## (?P<help>.+)$"
)
HELP_SECTION_CALL = re.compile(
    r"\$\(call help_section,[^,]+,(?P<category>\w+)\)"
)


@pytest.fixture(scope="module")
def makefile_text() -> str:
    return MAKEFILE.read_text(encoding="utf-8")


def _documented_targets(text: str) -> dict[str, str]:
    targets: dict[str, str] = {}
    for line in text.splitlines():
        match = DOCUMENTED_TARGET.match(line)
        if match:
            targets[match.group("name")] = match.group("help")
    return targets


def test_every_documented_target_declares_a_known_category(
    makefile_text: str,
) -> None:
    untagged = {
        name: help_text
        for name, help_text in _documented_targets(makefile_text).items()
        if not help_text.startswith(tuple(f"{tag}: " for tag in CATEGORIES))
    }
    assert not untagged, (
        f"These targets would not appear in `make help`: {sorted(untagged)}. "
        f"Prefix the help text with one of {CATEGORIES}, e.g. '## qa: ...'."
    )


def test_help_renders_every_category_used_by_a_target(
    makefile_text: str,
) -> None:
    rendered = set(HELP_SECTION_CALL.findall(makefile_text))
    used = {
        help_text.split(":", 1)[0]
        for help_text in _documented_targets(makefile_text).values()
        if help_text.split(":", 1)[0] in CATEGORIES
    }
    assert used <= rendered, (
        "Categories used by targets but never rendered: "
        f"{sorted(used - rendered)}"
    )


@pytest.mark.parametrize(
    "target",
    ["check", "check-fast", "check-docs", "worktree-new", "worktree-clean"],
)
def test_key_targets_stay_documented(makefile_text: str, target: str) -> None:
    assert target in _documented_targets(makefile_text)


def test_phony_covers_every_documented_target(makefile_text: str) -> None:
    declared = {
        name
        for line in makefile_text.splitlines()
        if line.startswith(".PHONY:")
        for name in line.removeprefix(".PHONY:").split()
    }
    # `.sync-stamp` is a real file target, never phony.
    documented = set(_documented_targets(makefile_text)) - {".sync-stamp"}
    assert (
        documented <= declared
    ), f"Documented but not .PHONY: {sorted(documented - declared)}"


def _outside_env(**extra: str) -> dict[str, str]:
    """An environment that neither the running `make` nor Git leaks into."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("GIT_", "MAKE", "MFLAGS"))
    }
    return {
        **env,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        **extra,
    }


def _make(
    folder: Path, *arguments: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", "-C", str(folder), "--no-print-directory", *arguments],
        env=env or _outside_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_fast_says_which_tests_it_skipped() -> None:
    # No gate to run and `true` for the test runner: only the report is left.
    done = _make(ROOT, "check-fast", "CHECK_TARGETS=", "PY=true")

    assert done.returncode == 0, done.stderr
    assert "make test-tui" in done.stdout


def test_check_fast_reports_no_skipped_test_after_a_failed_run() -> None:
    done = _make(ROOT, "check-fast", "CHECK_TARGETS=", "PY=false")

    assert done.returncode != 0
    assert "make test-tui" not in done.stdout


def test_a_missing_newest_python_is_named_with_the_way_out() -> None:
    done = _make(
        ROOT, "test-newest-python", "PYTHON_NEWEST=qbit-ops-no-such-python"
    )

    assert done.returncode != 0
    assert "qbit-ops-no-such-python" in done.stderr
    assert "PYTHON_NEWEST=" in done.stderr


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A repository with this Makefile, at the state of `origin/main`.

    `python` and `poetry` are stand-ins that only record what they are asked.
    """
    project = tmp_path / "project"
    (project / "tests" / "sub").mkdir(parents=True)
    shutil.copy(MAKEFILE, project / "Makefile")
    (project / ".python-version").write_text("3.99\n")
    for name in ("test_changed.py", "test_removed.py", "test_same.py"):
        (project / "tests" / name).write_text("")
    for command in (
        ["init", "--quiet"],
        ["add", "."],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "--quiet",
            "-m",
            "base",
        ],
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
    ):
        subprocess.run(
            ["git", *command], cwd=project, env=_outside_env(), check=True
        )
    log = tmp_path / "log"
    # The interpreter of the virtualenv that the stand-in `-m venv` creates.
    _script(tmp_path / "venv-python", f'echo python "$@" >>{log}')
    _script(
        tmp_path / "bin" / "python3.99",
        'if [ "$2" = venv ]; then\n'
        "  for folder; do :; done\n"
        '  mkdir -p "$folder/bin"\n'
        f'  cp {tmp_path / "venv-python"} "$folder/bin/python"\n'
        "fi",
    )
    _script(
        tmp_path / "bin" / "poetry",
        f'echo poetry "$VIRTUAL_ENV" "$@" >>{log}',
    )
    return project


def _newest(project: Path, *arguments: str) -> tuple[str, list[str]]:
    """Run the target; return what it printed and what it asked for."""
    bin_folder = project.parent / "bin"
    env = _outside_env(PATH=f"{bin_folder}{os.pathsep}{os.environ['PATH']}")
    done = _make(project, "test-newest-python", *arguments, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    log = project.parent / "log"
    return done.stdout, log.read_text().splitlines() if log.exists() else []


def test_newest_python_runs_the_test_files_that_changed(
    project: Path,
) -> None:
    (project / "tests" / "test_changed.py").write_text("# changed\n")
    (project / "tests" / "test_removed.py").unlink()
    (project / "tests" / "sub" / "test_new.py").write_text("")
    (project / "tests" / "helper.py").write_text("")

    _, asked = _newest(project)

    venv = project / ".venv-newest"
    install, run = asked
    assert install.startswith(f"poetry {venv} install ")
    assert [word for word in run.split() if word.endswith(".py")] == [
        "tests/sub/test_new.py",
        "tests/test_changed.py",
    ]


def test_newest_python_runs_the_tests_it_is_given(project: Path) -> None:
    _, asked = _newest(project, "TESTS=tests/test_same.py")

    assert asked[-1].endswith(" tests/test_same.py")


def test_newest_python_says_why_it_cannot_tell_what_changed(
    project: Path,
) -> None:
    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments],
            cwd=project,
            env=_outside_env(),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    # `origin/main` moves to a commit that shares no history with HEAD.
    tree = git("rev-parse", "HEAD^{tree}")
    author = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    other = git(*author, "commit-tree", tree, "-m", "other")
    git("update-ref", "refs/remotes/origin/main", other)

    done = _make(
        project,
        "test-newest-python",
        "PYTHON_NEWEST=python3",
    )

    assert done.returncode != 0
    assert "no common commit" in done.stderr
    assert "TESTS=" in done.stderr


def test_newest_python_runs_nothing_when_no_test_changed(
    project: Path,
) -> None:
    printed, asked = _newest(project)

    assert "TESTS=" in printed
    assert asked == []
    assert not (project / ".venv").exists()
    assert not (project / ".venv-newest").exists()

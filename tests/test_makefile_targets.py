"""Keep the Makefile's development interface aligned with the project template.

The template names the targets every project shares: a contributor who knows
one project types the same words in this one. This file lists them, so a
target dropped or renamed here fails a test instead of going unnoticed, and
checks that the Renovate configuration follows every version the Makefile
pins.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = REPO_ROOT / "Makefile"

COMMON_TARGETS = (
    "agents-init",
    "arch-check",
    "check",
    "check-agents",
    "check-ai",
    "check-docs",
    "check-fast",
    "check-image",
    "check-version",
    "check-versions",
    "ci",
    "ci-entrypoint",
    "deps-audit",
    "deps-outdated",
    "deps-outdated-all",
    "deps-update",
    "doctor",
    "format",
    "format-check",
    "help",
    "hooks-install",
    "image",
    "image-multiarch",
    "image-scan",
    "info",
    "install",
    "lint",
    "lock",
    "run",
    "sast",
    "secrets",
    "sync",
    "template-update",
    "test",
    "test-docker",
    "typecheck",
    "vulns",
)

# Targets of the list above this project does not define, with the reason.
DELIBERATELY_ABSENT = {
    "agents-init": (
        "links a checkout to a local agent tool; this repository tracks no"
        " agent instruction file, so there is nothing to link"
    ),
}

# Version pins no Renovate manager follows, with the reason.
UNTRACKED_PINS = {
    "COPIER_VERSION": "pinned to the version the project was generated with",
}


def _make(*args: str) -> str:
    return subprocess.run(
        ["make", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_the_makefile_offers_every_common_target_but_the_absent_ones() -> None:
    listed = set(re.findall(r"\x1b\[36m(\S+)\s*\x1b\[0m", _make("help")))

    missing = [
        name
        for name in COMMON_TARGETS
        if name not in listed and name not in DELIBERATELY_ABSENT
    ]
    assert not missing, f"Common targets missing from `make help`: {missing}"
    assert not listed & DELIBERATELY_ABSENT.keys()


MATRIX_ALIASES = ("test-qbit-matrix", "test-qbit-version")
STRICT_DOCTOR_ALIASES = ("docker-matrix-doctor", "demo-doctor")
MATRIX_ID = "qbit-5.2.3"


def _matrix_command(*args: str) -> str:
    """The one line of a dry run that starts the Docker matrix tests."""
    lines = [
        line
        for line in _make("-n", *args).splitlines()
        if "pytest tests/integration" in line
    ]
    assert len(lines) == 1, lines
    return lines[0]


def test_test_docker_owns_the_matrix_recipe_and_narrows_it_to_one_entry() -> (
    None
):
    whole = _matrix_command("test-docker")
    one = _matrix_command("test-docker", f"QBIT_MATRIX_ID={MATRIX_ID}")

    assert "docker and not capture" in whole
    assert "QBIT_MATRIX_ID" not in whole
    assert f"QBIT_MATRIX_ID={MATRIX_ID}" in one


@pytest.mark.parametrize("alias", MATRIX_ALIASES)
def test_the_older_matrix_names_run_the_test_docker_recipe(alias: str) -> None:
    arguments = (f"QBIT_MATRIX_ID={MATRIX_ID}",)

    assert _matrix_command(alias, *arguments) == _matrix_command(
        "test-docker", *arguments
    )


def test_test_qbit_version_still_refuses_to_run_without_an_id() -> None:
    result = subprocess.run(
        ["make", "test-qbit-version"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert MATRIX_ID in result.stderr


NO_DAEMON = "exit 1"
NO_COMPOSE_PLUGIN = 'test "$1" = version'


def _doctor_without_docker(
    tmp_path: Path, target: str, fake_docker: str = NO_DAEMON
) -> tuple[int, str]:
    """Run a doctor target with a `docker` made by the shell line given."""
    fake = tmp_path / "docker"
    fake.write_text(f"#!/bin/sh\n{fake_docker}\n", encoding="utf-8")
    fake.chmod(0o755)
    result = subprocess.run(
        ["make", target],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        },
    )
    return result.returncode, result.stdout + result.stderr


def test_doctor_reports_a_missing_docker_without_failing(
    tmp_path: Path,
) -> None:
    code, output = _doctor_without_docker(tmp_path, "doctor")

    assert code == 0, output
    assert "[OPTIONAL]" in output


@pytest.mark.parametrize("alias", STRICT_DOCTOR_ALIASES)
def test_the_doctor_aliases_fail_when_docker_is_missing(
    tmp_path: Path, alias: str
) -> None:
    code, output = _doctor_without_docker(tmp_path, alias)

    assert code != 0, output
    assert "[MISSING]" in output


@pytest.mark.parametrize(
    ("target", "expected_code"),
    [("docker-matrix-doctor", 0), ("demo-doctor", 2)],
)
def test_only_the_demo_needs_the_compose_plugin(
    tmp_path: Path, target: str, expected_code: int
) -> None:
    code, output = _doctor_without_docker(tmp_path, target, NO_COMPOSE_PLUGIN)

    assert code == expected_code, output


def test_lint_only_lints_and_check_still_runs_the_other_static_gates() -> None:
    lint = _make("-n", "lint")
    check = _make("-n", "check")

    assert "ruff check" in lint
    assert "black" not in lint and "pyright" not in lint
    for gate in ("black --check", "pyright", "shellcheck --shell=sh"):
        assert gate in check, gate


def test_arch_check_runs_test_files_that_exist() -> None:
    recipe = _make("-n", "arch-check")
    files = re.findall(r"tests/test_\w+\.py", recipe)

    assert files
    assert [name for name in files if not (REPO_ROOT / name).is_file()] == []


def _makefile_managers() -> list[re.Pattern[str]]:
    config = json.loads(
        (REPO_ROOT / "renovate.json").read_text(encoding="utf-8")
    )
    patterns = []
    for manager in config.get("customManagers", []):
        if not any(
            re.search(pattern.strip("/"), "Makefile")
            for pattern in manager.get("managerFilePatterns", [])
        ):
            continue
        for expression in manager["matchStrings"]:
            # Renovate reads JavaScript named groups: `(?<name>`.
            patterns.append(
                re.compile(re.sub(r"\(\?<(?![=!])", "(?P<", expression))
            )
    return patterns


def test_renovate_follows_every_version_the_makefile_pins() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    pinned = set(re.findall(r"^([A-Z_]+_VERSION) :=", text, re.MULTILINE))
    followed = {
        name
        for pattern in _makefile_managers()
        for match in pattern.finditer(text)
        for name in re.findall(r"([A-Z_]+_VERSION) :=", match.group(0))
    }

    unfollowed = pinned - followed - UNTRACKED_PINS.keys()
    assert not unfollowed, (
        f"No Renovate manager follows {sorted(unfollowed)}: put a"
        " `# renovate: datasource=... depName=...` line above each pin."
    )


@pytest.mark.parametrize("name", sorted(UNTRACKED_PINS))
def test_an_untracked_pin_is_still_a_pin_of_the_makefile(name: str) -> None:
    assert re.search(
        rf"^{name} :=", MAKEFILE.read_text(encoding="utf-8"), re.MULTILINE
    )

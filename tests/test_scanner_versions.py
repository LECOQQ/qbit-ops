"""A scanner test skips on another version than the pinned one, never in CI.

Both real test files run here, against stand-in scanners that only answer
the version question: a test that was not skipped therefore fails.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _stand_in(folder: Path, name: str, version: str) -> Path:
    binary = folder / name
    # Like Opengrep, it dies when the configuration folder does not exist.
    binary.write_text(
        "#!/bin/sh\n"
        '[ -d "$XDG_CONFIG_HOME" ] || exit 2\n'
        f'case "$1" in version|--version) echo {version} ;; *) exit 3 ;; esac\n'
    )
    binary.chmod(0o755)
    return binary


def _outcome(test_file: str, folder: Path, ci: str | None) -> str:
    env = {
        **os.environ,
        "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
        "OPENGREP_BIN": str(folder / "opengrep"),
        "SEMGREP_BIN": str(folder / "semgrep"),
        "XDG_CONFIG_HOME": str(folder / "never-created"),
    }
    env.pop("CI", None)
    if ci is not None:
        env["CI"] = ci
    # `--noconftest` is how the SAST job of CI runs the engine tests.
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            f"tests/{test_file}",
            "--noconftest",
            "-rs",
            "-p",
            "no:cacheprovider",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout


@pytest.mark.parametrize(
    ("test_file", "tools", "skipped", "run"),
    [
        ("test_gitleaks_config.py", ["gitleaks"], "4 skipped", "4 failed"),
        (
            "test_sast_engines.py",
            ["opengrep", "semgrep"],
            "1 passed, 3 skipped",
            "3 failed, 1 passed",
        ),
    ],
)
def test_another_scanner_version_skips_locally_and_never_in_ci(
    tmp_path: Path,
    test_file: str,
    tools: list[str],
    skipped: str,
    run: str,
) -> None:
    for tool in tools:
        _stand_in(tmp_path, tool, "0.0.1")

    local = _outcome(test_file, tmp_path, ci=None)
    assert skipped in local, local
    assert f"{tools[0]} 0.0.1" in local

    in_ci = _outcome(test_file, tmp_path, ci="true")
    assert run in in_ci, in_ci
    assert "skipped" not in in_ci

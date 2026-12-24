"""A scanner test skips on another version than the pinned one, never in CI.

Both real test files run here, against stand-in scanners that only answer
the version question: a test that was not skipped therefore fails.
"""

from __future__ import annotations

import os
import re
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


def _tally(output: str) -> dict[str, int]:
    """The counts on pytest's last line, by outcome."""
    last = output.strip().splitlines()[-1]
    found = re.findall(r"(\d+) (passed|failed|skipped|error)", last)
    return {outcome: int(count) for count, outcome in found}


# `without_scanner` counts the tests that ask for none: they pass either way.
# All the others, however many, skip locally and fail in CI.
@pytest.mark.parametrize(
    ("test_file", "tools", "without_scanner"),
    [
        ("test_gitleaks_config.py", ["gitleaks"], 0),
        ("test_sast_engines.py", ["opengrep", "semgrep"], 1),
    ],
)
def test_another_scanner_version_skips_locally_and_never_in_ci(
    tmp_path: Path,
    test_file: str,
    tools: list[str],
    without_scanner: int,
) -> None:
    for tool in tools:
        _stand_in(tmp_path, tool, "0.0.1")
    passing = {"passed": without_scanner} if without_scanner else {}

    local = _outcome(test_file, tmp_path, ci=None)
    asking = _tally(local).get("skipped", 0)
    assert asking, local
    assert _tally(local) == {"skipped": asking, **passing}, local
    assert f"{tools[0]} 0.0.1" in local

    in_ci = _outcome(test_file, tmp_path, ci="true")
    assert _tally(in_ci) == {"failed": asking, **passing}, in_ci

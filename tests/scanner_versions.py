"""Tell a scanner test that the local tool is not the pinned one.

Standard library only: the SAST job of CI runs its test file with
`--noconftest`, in an environment that holds none of the project's
dependencies.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Each pin stays where the tool is run from: here is only where to read it,
# and how to ask a binary for its own.
_SCANNERS = {
    "gitleaks": ("Makefile", r"^GITLEAKS_VERSION := v([\d.]+)@", "version"),
    "opengrep": (
        "scripts/sast.sh",
        r'^OPENGREP_VERSION="v([\d.]+)"',
        "--version",
    ),
    "semgrep": (
        "scripts/sast.sh",
        r'^SEMGREP_VERSION="([\d.]+)"',
        "--version",
    ),
}


def pinned_version(tool: str) -> str:
    source, pattern, _ = _SCANNERS[tool]
    found = re.search(
        pattern, (ROOT / source).read_text(encoding="utf-8"), re.MULTILINE
    )
    assert found, f"no pinned version of {tool} in {source}"
    return found.group(1)


def version_gap(tool: str, binary: str) -> str | None:
    """Why a test of `binary` is to be skipped here, or None.

    Never a reason in CI, where the tool is installed at the pinned version:
    a test that skipped there would not run anywhere that blocks.
    """
    if os.environ.get("CI"):
        return None
    # A home that exists: Opengrep dies on a missing one, and the test suite
    # points `HOME` at a directory it only half creates.
    with tempfile.TemporaryDirectory() as home:
        answer = subprocess.run(
            [binary, _SCANNERS[tool][2]],
            env={
                **os.environ,
                "HOME": home,
                "XDG_CONFIG_HOME": home,
                "SEMGREP_ENABLE_VERSION_CHECK": "0",
            },
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    found = re.search(r"\d+\.\d+\.\d+", answer)
    local = found.group(0) if found else "of an unknown version"
    pinned = pinned_version(tool)
    if local == pinned:
        return None
    return f"{binary} is {tool} {local}, the pinned one is {pinned}"

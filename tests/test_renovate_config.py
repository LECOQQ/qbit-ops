"""Run every `matchStrings` of renovate.json on the file it is meant to read.

A pattern that matches nothing is silent: Renovate raises no PR and the
dependency stays pinned. Renovate compiles each `matchStrings` with the `g`
flag only (`lib/modules/manager/custom/regex/strategies.ts`, `regEx(matchString,
'g')`), so `^` anchors at the start of the file, not of a line; the patterns
are run here with no flag as well. The only change is the group syntax, which
Python spells `(?P<name>`.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((REPO_ROOT / "renovate.json").read_text(encoding="utf-8"))
MANAGERS: list[dict[str, Any]] = CONFIG["customManagers"]
SAST_SOURCES = REPO_ROOT / ".sast" / "sources"


def _tracked_files() -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [name for name in listing.stdout.split("\0") if name]


def _regex(pattern: str) -> re.Pattern[str]:
    """Compile a Renovate pattern the way Renovate does: no flag."""
    return re.compile(re.sub(r"\(\?<(?![=!])", "(?P<", pattern))


def _files_of(manager: dict[str, Any]) -> list[str]:
    patterns = []
    for entry in manager["managerFilePatterns"]:
        assert entry.startswith("/") and entry.endswith("/"), entry
        patterns.append(re.compile(entry[1:-1]))
    return [
        name
        for name in _tracked_files()
        if any(pattern.search(name) for pattern in patterns)
    ]


@pytest.mark.parametrize(
    "manager", MANAGERS, ids=[m["description"][:50] for m in MANAGERS]
)
def test_every_pattern_finds_a_dependency_in_its_real_file(
    manager: dict[str, Any],
) -> None:
    files = _files_of(manager)
    assert files, manager["managerFilePatterns"]

    for pattern in manager["matchStrings"]:
        compiled = _regex(pattern)
        found = [
            match
            for name in files
            for match in compiled.finditer(
                (REPO_ROOT / name).read_text(encoding="utf-8")
            )
        ]
        assert found, f"{pattern!r} matches nothing in {files}"


def test_each_sast_rule_source_is_found_and_nothing_else() -> None:
    """The comments and the `exclude` line carry the same words as a source."""
    text = SAST_SOURCES.read_text(encoding="utf-8")
    expected = [
        tuple(line.split()[:2])
        for line in text.splitlines()
        if line and not line.startswith(("#", "exclude "))
    ]
    manager = next(
        m for m in MANAGERS if "/^\\.sast/sources$/" in m["managerFilePatterns"]
    )

    found = [
        (match["depName"], match["currentDigest"])
        for pattern in manager["matchStrings"]
        for match in _regex(pattern).finditer(text)
    ]

    assert expected
    assert found == expected

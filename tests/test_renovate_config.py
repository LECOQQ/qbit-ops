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


def _said_of(**dependency: str) -> dict[str, Any]:
    """What the rules of the project set on a dependency: all of those that
    match it apply, the last one wins. A name after `!` is left out."""

    def matches(key: str, names: list[str]) -> bool:
        value = dependency.get(key, "")
        wanted = [name for name in names if not name.startswith("!")]
        return f"!{value}" not in names and (not wanted or value in wanted)

    said: dict[str, Any] = {}
    for rule in CONFIG["packageRules"]:
        if all(matches(k, v) for k, v in rule.items() if k.startswith("match")):
            said |= rule
    return said


@pytest.mark.parametrize(
    ("manager", "asked"),
    [
        ("dockerfile", True),
        ("docker-compose", True),
        ("github-actions", True),
        ("pyenv", False),
    ],
)
def test_a_digest_is_asked_for_only_where_it_can_be_written(
    manager: str, asked: bool
) -> None:
    """`.python-version` holds a bare version: an update that asks for a digest
    there fails, and the image digest of the same branch with it."""
    said = _said_of(
        matchManagers=manager, matchDatasources="docker", matchDepNames="python"
    )

    assert said.get("pinDigests", False) is asked


def test_a_homebrew_action_is_read_with_its_four_numbers_and_once() -> None:
    workflow = REPO_ROOT / ".github" / "workflows" / "publish.yml"
    text = workflow.read_text(encoding="utf-8")
    manager = next(m for m in MANAGERS if "Homebrew" in m["description"])
    (pattern,) = manager["matchStrings"]
    found = [
        (match["depName"], match["currentValue"])
        for match in _regex(pattern).finditer(text)
    ]

    assert len(found) == text.count("uses: Homebrew/") > 0
    for name, tag in found:
        assert re.fullmatch(r"\d{4}\.\d\d\.\d\d\.\d+", tag), tag
        said = _said_of(matchManagers="github-actions", matchDepNames=name)
        assert said["enabled"] is False


def test_each_sast_rule_source_is_found_and_nothing_else() -> None:
    """The comments and the `exclude` line carry the same words as a source.

    Renovate looks the digest up on the captured branch, so a branch the
    repository does not have means no update, ever.
    """
    text = SAST_SOURCES.read_text(encoding="utf-8")
    commits = [
        tuple(line.split()[:2])
        for line in text.splitlines()
        if line and not line.startswith(("#", "exclude "))
    ]
    # The default branch of each upstream repository: semgrep-rules has no
    # `main`.
    branches = {
        "semgrep/semgrep-rules": "develop",
        "trailofbits/semgrep-rules": "main",
    }
    manager = next(
        m for m in MANAGERS if "/^\\.sast/sources$/" in m["managerFilePatterns"]
    )
    assert "currentValueTemplate" not in manager

    found = [
        (match["depName"], match["currentDigest"], match["currentValue"])
        for pattern in manager["matchStrings"]
        for match in _regex(pattern).finditer(text)
    ]

    assert commits
    assert found == [(name, sha, branches[name]) for name, sha in commits]

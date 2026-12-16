#!/usr/bin/env python3
"""Check that README.fr.md says which version of README.md it translates.

README.fr.md starts with `<!-- translates: README.md <fingerprint> -->`. The
fingerprint is the SHA-256 (first 12 hex digits) of README.md without its
`x-release-please-version` lines, which a release bumps on its own. A change
to README.md without a matching marker fails; the fix is to update the
translation, then run `python3 scripts/check_readme_translation.py --update`.
The release-bumped lines must also agree in both files.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = re.compile(r"\A<!-- translates: README\.md ([0-9a-f]{12}) -->\n")
RELEASE_LINE = "x-release-please-version"
UPDATE = "python3 scripts/check_readme_translation.py --update"


def fingerprint(english: str) -> str:
    kept = [line for line in english.splitlines() if RELEASE_LINE not in line]
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()[:12]


def release_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if RELEASE_LINE in line]


def problems(english: str, french: str) -> list[str]:
    found = MARKER.match(french)
    expected = fingerprint(english)
    out = []
    if found is None:
        out.append(
            "README.fr.md must start with "
            f"`<!-- translates: README.md {expected} -->`."
        )
    elif found[1] != expected:
        out.append(
            f"README.md is now {expected}, README.fr.md translates {found[1]}."
        )
    if out:
        out.append(f"Update the translation, then run: {UPDATE}")
    if release_lines(english) != release_lines(french):
        out.append(
            "The `x-release-please-version` lines differ between README.md "
            "and README.fr.md: copy the version in."
        )
    return out


def main(argv: list[str]) -> int:
    english = (ROOT / "README.md").read_text(encoding="utf-8")
    path = ROOT / "README.fr.md"
    french = path.read_text(encoding="utf-8")
    if argv == ["--update"]:
        marker = f"<!-- translates: README.md {fingerprint(english)} -->\n"
        path.write_text(
            marker + MARKER.sub("", french, count=1), encoding="utf-8"
        )
        return 0
    errors = problems(english, french)
    for error in errors:
        print(f"check_readme_translation: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

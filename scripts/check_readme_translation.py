#!/usr/bin/env python3
"""Check that each French file says which English version it translates.

README.fr.md starts with `<!-- translates: README.md <fingerprint> -->`. Each
French page of the reference and of the TUI under docs/fr carries the same
marker just after its front matter, naming the English page its
`translation:` line points to. The
fingerprint is the SHA-256 (first 12 hex digits) of the English file without
its `x-release-please-version` lines, which a release bumps on its own.

A change to an English file without a matching marker fails; the fix is to
update the translation, then run
`python3 scripts/check_readme_translation.py --update`. The release-bumped
lines must also agree in both files. An English reference page without a
French page fails too, as does a French page without an English one.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
# The front matter, when there is one, then the marker: neither shows.
MARKER = re.compile(
    r"\A(?P<head>(?:---\n.*?\n---\n)?)"
    r"(?:<!-- translates: (?P<source>\S+) (?P<print>[0-9a-f]{12}) -->\n)?",
    re.DOTALL,
)
TRANSLATION = re.compile(r"^translation: (\S+)/$", re.MULTILINE)
# The pages at the top of docs/; all of docs/reference/ and docs/tui/ are too.
REFERENCE_PAGES = (
    "COMMANDS.md",
    "ERRORS_AND_EXIT_CODES.md",
    "FILTERS.md",
    "INSTALL.md",
    "MCP.md",
    "THEMES.md",
)
RELEASE_LINE = "x-release-please-version"
UPDATE = "python3 scripts/check_readme_translation.py --update"


def fingerprint(english: str) -> str:
    kept = [line for line in english.splitlines() if RELEASE_LINE not in line]
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()[:12]


def release_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if RELEASE_LINE in line]


def top(french: str) -> re.Match[str]:
    """The front matter and the marker: both may be absent."""
    return cast(re.Match[str], MARKER.match(french))


def problems(
    english: str,
    french: str,
    source: str = "README.md",
    name: str = "README.fr.md",
) -> list[str]:
    found = top(french)
    expected = fingerprint(english)
    out = []
    if found["print"] is None:
        out.append(
            f"{name} must carry `<!-- translates: {source} {expected} -->` "
            "on its first line, or just after its front matter."
        )
    elif (found["source"], found["print"]) != (source, expected):
        out.append(
            f"{source} is now {expected}, "
            f"{name} translates {found['source']} {found['print']}."
        )
    if out:
        out.append(f"Update the translation, then run: {UPDATE}")
    if release_lines(english) != release_lines(french):
        out.append(
            f"The `{RELEASE_LINE}` lines differ between {source} "
            f"and {name}: copy the version in."
        )
    return out


def marked(english: str, french: str, source: str) -> str:
    """The French text with the marker of this English one."""
    found = top(french)
    marker = f"<!-- translates: {source} {fingerprint(english)} -->\n"
    return found["head"] + marker + french[found.end() :]


def translations(root: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """The (English, French) files to compare, and the pages left alone."""
    docs = root / "docs"
    named = [docs / name for name in REFERENCE_PAGES]
    english = {
        page.relative_to(root).as_posix()
        for page in [
            *named,
            *docs.glob("reference/*.md"),
            *docs.glob("tui/*.md"),
        ]
        if page.is_file()
    }
    pairs = [("README.md", "README.fr.md")]
    alone = []
    french = [
        *docs.glob("fr/*.md"),
        *docs.glob("fr/reference/*.md"),
        *docs.glob("fr/tui/*.md"),
    ]
    for page in sorted(french):
        if page == docs / "fr" / "index.md":
            continue
        name = page.relative_to(root).as_posix()
        head = top(page.read_text(encoding="utf-8"))["head"]
        found = TRANSLATION.search(head)
        source = f"docs/{found[1]}.md" if found else ""
        if found and source not in english:
            # A folder is named by its index page.
            source = f"docs/{found[1]}/index.md"
        if source in english:
            pairs.append((source, name))
        else:
            alone.append(
                f"{name} translates no English reference page: "
                "name one in its `translation:` line."
            )
    for source in sorted(english - {source for source, _ in pairs}):
        alone.append(f"{source} has no French page under docs/fr.")
    return pairs, alone


def main(argv: list[str], root: Path = ROOT) -> int:
    pairs, errors = translations(root)
    for source, name in pairs:
        english = (root / source).read_text(encoding="utf-8")
        path = root / name
        french = path.read_text(encoding="utf-8")
        if argv == ["--update"]:
            path.write_text(marked(english, french, source), encoding="utf-8")
        else:
            errors += problems(english, french, source, name)
    for error in errors:
        print(f"check_readme_translation: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Put the no-break spaces of French typography into the French pages.

French puts one before `: ; ? !` and `»`, and after `«`, so that a sign never
starts a line. A plain space is easy to type instead. Given pages are fixed,
or every page under docs/fr when none is given. Code blocks and code spans are
left alone.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = re.compile(r"(^[ \t]*```.*?^[ \t]*```|`[^`\n]*`)", re.M | re.S)
# A sign followed by a letter or a mark is something else: `![`, `:---`.
SPACE = re.compile(r" (?=»|[:;?!](?!\S))|(?<=«) ")


def fix(text: str) -> str:
    """The text with its no-break spaces, outside code."""
    parts = CODE.split(text)
    return "".join(
        part if index % 2 else SPACE.sub("\u00a0", part)
        for index, part in enumerate(parts)
    )


def main(argv: list[str]) -> int:
    pages = [Path(name) for name in argv]
    for page in pages or sorted((ROOT / "docs" / "fr").rglob("*.md")):
        text = page.read_text(encoding="utf-8")
        fixed = fix(text)
        if fixed != text:
            page.write_text(fixed, encoding="utf-8")
            print(f"french_spaces: fixed {page}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Keep `docs/llms.txt`, the page list AI agents read, equal to the menu."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))[
    "project"
]


def _pages(nav: list[dict[str, Any]]) -> set[str]:
    pages: set[str] = set()
    for entry in nav:
        for target in entry.values():
            pages |= _pages(target) if isinstance(target, list) else {target}
    return pages


def test_llms_txt_lists_every_english_page() -> None:
    text = (ROOT / "docs" / "llms.txt").read_text(encoding="utf-8")
    listed = set(
        re.findall(rf"\({re.escape(PROJECT['site_url'])}([^)]*)\)", text)
    )
    english = {
        page for page in _pages(PROJECT["nav"]) if not page.startswith("fr/")
    }
    # The address of a folder's index page is the folder.
    expected = {
        page.removesuffix(".md").removesuffix("/index") + "/"
        for page in english - {"index.md"}
    }

    assert listed == expected | {"fr/"}

"""Every picture and recording the READMEs and the docs cite is committed.

A missing one breaks nothing else: the page shows an empty frame.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MEDIA = re.compile(r"assets/([\w.-]+\.(?:gif|jpe?g|mp4|png|svg|webm|webp))\b")


def test_every_cited_media_file_is_in_docs_assets() -> None:
    pages = [REPO_ROOT / "README.md", REPO_ROOT / "README.fr.md"]
    pages += (REPO_ROOT / "docs").rglob("*.md")
    cited = {
        name
        for page in pages
        for name in MEDIA.findall(page.read_text(encoding="utf-8"))
    }
    present = {path.name for path in (REPO_ROOT / "docs/assets").iterdir()}

    assert cited
    assert sorted(cited - present) == []

#!/usr/bin/env python3
"""Check the built site: its media exist, and its old anchors still lead.

`zensical build --strict` follows the links of a page, not the files its
HTML asks a browser to load, and knows nothing of the links written
elsewhere to a section that has since moved.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
ATTRIBUTES = {
    "img": ("src", "srcset"),
    "source": ("src", "srcset"),
    "video": ("src", "poster"),
}
# The address of each `srcset` candidate, without its descriptor.
CANDIDATE = re.compile(r"[\s,]*(\S*[^\s,])(?:,+|[^,]*)")
OLD_ANCHORS = REPO_ROOT / "scripts" / "old_anchors.txt"
# The script that sends an old anchor on, and the table inside it.
MOVED_SCRIPT = "javascripts/moved-anchors.js"
MOVED_TABLE = re.compile(r"const moved = (\{.*?\});", re.DOTALL)


class _References(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []
        self.ids: set[str] = set()
        self.scripts: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = dict(attrs)
        if identifier := values.get("id"):
            self.ids.add(identifier)
        if tag == "script" and (source := values.get("src")):
            self.scripts.append(source)
        for name, value in attrs:
            if name not in ATTRIBUTES.get(tag, ()):
                continue
            if name == "srcset":
                self.found += CANDIDATE.findall(value or "")
            else:
                self.found.append((value or "").strip())


def missing_files(site: Path, site_url: str) -> list[tuple[str, str]]:
    """Each (page, reference) of `site` that names no file of the site.

    An address on the host of `site_url` must lead to a file under its
    path; other hosts and `data:` addresses are not followed.
    """
    home = urlsplit(site_url)
    missing = []
    for page in sorted(site.rglob("*.html")):
        name = page.relative_to(site).as_posix()
        references = _References()
        references.feed(page.read_text(encoding="utf-8"))
        for reference in dict.fromkeys(references.found):
            address = urljoin(urljoin(site_url, name), reference)
            target = urlsplit(address)
            if target.netloc != home.netloc:
                continue
            file = site / unquote(target.path.removeprefix(home.path))
            # An empty address names the page itself, which is no picture.
            if not (
                reference
                and target.path.startswith(home.path)
                and file.is_file()
            ):
                missing.append((name, reference))
    return missing


def broken_anchors(
    site: Path, site_url: str, old: list[str]
) -> list[tuple[str, str]]:
    """Each (anchor, fault) keeping an anchor from leading to a section.

    An anchor of `old` is written `page/#fragment`. It leads where the
    table of the redirect script says, or else to itself.
    """
    if not old:
        return []
    script = site / MOVED_SCRIPT
    table = (
        MOVED_TABLE.search(script.read_text(encoding="utf-8"))
        if script.is_file()
        else None
    )
    moved: dict[str, str] = json.loads(table[1]) if table else {}
    pages: dict[str, _References | None] = {}

    def built(page: str) -> _References | None:
        if page not in pages:
            file = site / page / "index.html"
            pages[page] = None
            if file.is_file():
                pages[page] = parsed = _References()
                parsed.feed(file.read_text(encoding="utf-8"))
        return pages[page]

    broken = []
    for anchor in old:
        destination = moved.get(anchor, anchor)
        page, _, fragment = destination.partition("#")
        parsed = built(page)
        if parsed is None or (fragment and fragment not in parsed.ids):
            broken.append((anchor, f"leads nowhere: {destination}"))

    path = urlsplit(site_url).path + MOVED_SCRIPT
    frozen = set(old)
    for anchor in moved:
        page, _, fragment = anchor.partition("#")
        parsed = built(page)
        if anchor not in frozen:
            broken.append((anchor, "is redirected but is no old anchor"))
        if parsed is None:
            continue
        if fragment in parsed.ids:
            broken.append((anchor, "is redirected but is still in its page"))
        address = urljoin(site_url, f"{page}index.html")
        if path not in (
            urlsplit(urljoin(address, source)).path for source in parsed.scripts
        ):
            broken.append(
                (anchor, f"is on a page that does not load {MOVED_SCRIPT}")
            )
    return broken


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "site", nargs="?", type=Path, default=REPO_ROOT / "site"
    )
    site: Path = parser.parse_args(argv).site
    project = tomllib.loads(
        (REPO_ROOT / "zensical.toml").read_text(encoding="utf-8")
    )["project"]

    if not any(site.rglob("*.html")):
        print(f"ERROR: no page under {site}.", file=sys.stderr)
        return 1
    missing = missing_files(site, project["site_url"])
    for page, reference in missing:
        print(f"ERROR: {page} asks for a missing file: {reference}")
    old = [
        line
        for line in OLD_ANCHORS.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    broken = broken_anchors(site, project["site_url"], old)
    for anchor, fault in broken:
        print(f"ERROR: {anchor} {fault}")
    return 1 if missing or broken else 0


if __name__ == "__main__":
    raise SystemExit(main())

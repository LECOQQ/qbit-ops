#!/usr/bin/env python3
"""Check that every picture, video and poster of the built site exists.

`zensical build --strict` follows the links of a page, not the files its
HTML asks a browser to load.
"""

from __future__ import annotations

import argparse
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


class _References(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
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
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())

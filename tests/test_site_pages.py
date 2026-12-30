"""Keep the pages of the site alike: titles, section signs, descriptions."""

from __future__ import annotations

import re
import tomllib
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from check_readme_translation import REFERENCE_PAGES

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
HOME = {"index.md", "fr/index.md"}


def _listed(nav: list[dict[str, Any]]) -> set[str]:
    pages: set[str] = set()
    for entry in nav:
        for target in entry.values():
            pages |= _listed(target) if isinstance(target, list) else {target}
    return pages


PROJECT = tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))[
    "project"
]
SITE = PROJECT["site_url"]
PAGES = sorted(_listed(PROJECT["nav"]))


def _text(page: str) -> str:
    return (DOCS / page).read_text(encoding="utf-8")


def _titles(page: str, level: int) -> list[str]:
    prose = re.sub(r"^```.*?^```", "", _text(page), flags=re.M | re.S)
    return re.findall(rf"^#{{{level}}} (.+)$", prose, re.MULTILINE)


def _has_sign(title: str) -> bool:
    return unicodedata.category(title[0]) == "So"


def _meta(page: str, key: str) -> str:
    match = re.search(rf'^{key}: "(.+)"$', _text(page), re.MULTILINE)
    assert match, f"{page} has no {key} in its front matter"
    return match[1]


def _translation(page: str) -> str | None:
    match = re.search(r"^translation: (.+)$", _text(page), re.MULTILINE)
    if not match:
        return None
    address = match[1].removeprefix(".")
    if address in {"", "fr/"} or (DOCS / address / "index.md").is_file():
        return f"{address}index.md"
    return f"{address.removesuffix('/')}.md"


def test_a_page_and_its_translation_name_each_other() -> None:
    """The EN / FR switch and the search engines follow `translation`."""
    pairs = {page: other for page in PAGES if (other := _translation(page))}
    written = {
        path.relative_to(DOCS).as_posix()
        for pattern in (
            "index.md",
            "recipes/*.md",
            "reference/*.md",
            "tui/*.md",
            "fr/**/*.md",
            *REFERENCE_PAGES,
        )
        for path in DOCS.glob(pattern)
    }

    assert pairs.keys() == written, "a page is missing from the menu"
    assert all(pairs.get(other) == page for page, other in pairs.items())
    for page in PAGES:
        french = re.search(r"^lang: fr$", _text(page), re.MULTILINE)
        assert bool(french) == page.startswith("fr/"), page


@pytest.mark.parametrize("page", PAGES)
def test_only_section_titles_wear_a_sign(page: str) -> None:
    (title,) = _titles(page, 1)
    signs = {_has_sign(section) for section in _titles(page, 2)}

    assert not _has_sign(title)
    assert signs == {page not in HOME}


def test_a_recipe_wears_the_same_signs_in_both_languages() -> None:
    for page in PAGES:
        other = re.search(
            r"^translation: (recipes/.+)/$", _text(page), re.MULTILINE
        )
        if other:
            english = _titles(f"{other[1]}.md", 2)
            french = _titles(page, 2)
            assert [t[0] for t in french] == [t[0] for t in english], page


@pytest.mark.parametrize(
    "page", [page for page in PAGES if page.startswith("fr/")]
)
def test_french_signs_never_start_a_line(page: str) -> None:
    """A colon or a question mark follows a no-break space in French."""
    body = _text(page).split("\n---\n", 1)[1]
    prose = re.sub(r"^```.*?^```|`[^`\n]*`", "x", body, flags=re.M | re.S)

    assert not re.findall(r".{0,20} [:;?!»](?:\s|$)|« .{0,20}", prose)


@pytest.mark.parametrize(
    "source", ["README.md", "README.fr.md", "pyproject.toml"]
)
def test_a_link_to_the_site_names_one_of_its_pages(source: str) -> None:
    text = (ROOT / source).read_text(encoding="utf-8")
    links = re.findall(rf"{re.escape(SITE)}([^)\"#]*)", text)
    known = {
        re.sub(r"(^|/)index/$", r"\1", page.removesuffix(".md") + "/")
        for page in PAGES
    }

    assert links
    assert set(links) <= known


@pytest.mark.parametrize("key", ["title", "description"])
def test_every_page_introduces_itself(key: str) -> None:
    values = [_meta(page, key) for page in PAGES]

    assert len(set(values)) == len(PAGES)

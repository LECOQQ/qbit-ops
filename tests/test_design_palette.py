"""Keep the palette of `docs/DESIGN.md` equal to the site, and readable.

The site states each colour as a `--qo-<role>` variable, one block per
scheme. The contrast is the one WCAG 2 defines: 4.5 for text.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
ROW = re.compile(
    r"^\| `(?P<role>[a-z]+)` \| `(?P<dark>#[0-9a-f]{6})` "
    r"\| `(?P<light>#[0-9a-f]{6})` \|",
    re.MULTILINE,
)
VARIABLE = re.compile(r"--qo-(?P<role>[a-z]+): (?P<value>#[0-9a-f]{6});")
SCHEMES = {"dark": "slate", "light": "default"}
STATES = {"ok", "warning", "error"}
NOT_ON_THE_SITE = {"warning", "error"}
TEXT_ROLES = ("fg", "soft", "accent", "string", *sorted(STATES))
MINIMUM_CONTRAST = 4.5


def _documented(scheme: str) -> dict[str, str]:
    text = (ROOT / "docs" / "DESIGN.md").read_text(encoding="utf-8")
    return {match["role"]: match[scheme] for match in ROW.finditer(text)}


def _applied(scheme: str) -> dict[str, str]:
    css = (ROOT / "docs" / "stylesheets" / "site.css").read_text("utf-8")
    opening = f'body[data-md-color-scheme="{SCHEMES[scheme]}"] {{'
    block = css.split(opening, 1)[1].split("}", 1)[0]
    return {match["role"]: match["value"] for match in VARIABLE.finditer(block)}


def _luminance(colour: str) -> float:
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(one: str, other: str) -> float:
    low, high = sorted((_luminance(one), _luminance(other)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("scheme", SCHEMES)
def test_the_site_wears_the_documented_colours(scheme: str) -> None:
    documented = _documented(scheme)
    applied = _applied(scheme)

    assert documented.keys() - NOT_ON_THE_SITE == applied.keys()
    assert applied == {role: documented[role] for role in applied}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("ground", ["bg", "panel"])
@pytest.mark.parametrize("role", TEXT_ROLES)
def test_every_text_colour_is_readable(
    scheme: str, ground: str, role: str
) -> None:
    colours = _documented(scheme)

    assert _contrast(colours[role], colours[ground]) >= MINIMUM_CONTRAST

"""No named colour in the TUI outside `theme.py`."""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

import pytest
from rich.color import ANSI_COLOR_NAMES
from textual.color import Color, ColorParseError

from tests.support import production_python_files

_TUI = Path(__file__).resolve().parent.parent / "src" / "qbit_ops" / "tui"
_THEME = _TUI / "theme.py"

_STYLE_WORDS = frozenset(
    "b blink bold dim i italic not on overline r reverse s strike u "
    "underline".split()
)
_MARKUP_TAG = re.compile(r"\[([^\[\]/]+)\]")
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_COLOUR_RULE = re.compile(
    r"(?:color|background|border|outline|tint)[\w-]*\s*:\s*([^;{}]+)"
)

# Sites left to name a colour, one entry per site: a new one fails, and so
# does a fixed one until it leaves this list.
_PENDING: Counter[tuple[str, str]] = Counter(
    {
        ("state.py", "bold yellow"): 2,  # connecting, reconnecting banners
        ("state.py", "bold red"): 3,  # login, configuration, internal
    }
)


def _is_colour_name(word: str) -> bool:
    if word in ANSI_COLOR_NAMES or word.startswith("ansi_"):
        return True

    if not word.isalpha() or word == "transparent":
        return False

    try:
        Color.parse(word)
    except ColorParseError:
        return False

    return True


def _is_colour_style(text: str) -> bool:
    """Whether `text` is a Rich style, and one that names a colour."""
    words = text.split()
    colours = [word for word in words if _is_colour_name(word)]

    return bool(colours) and all(
        word in _STYLE_WORDS or word in colours for word in words
    )


def _named_colours_in_css(css: str) -> list[str]:
    return [
        word
        for value in _CSS_COLOUR_RULE.findall(_CSS_COMMENT.sub("", css))
        for word in value.split()
        if _is_colour_name(word)
    ]


def _named_colours_in_text(text: str) -> list[str]:
    found = [tag for tag in _MARKUP_TAG.findall(text) if _is_colour_style(tag)]

    if _is_colour_style(text):
        found.append(text)

    return found + _named_colours_in_css(text)


def _named_colours_in_python(source: str) -> list[str]:
    tree = ast.parse(source)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }

    return [
        found
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        for found in _named_colours_in_text(node.value)
    ]


def test_the_tui_names_a_colour_only_in_its_theme() -> None:
    found: Counter[tuple[str, str]] = Counter()

    for path in production_python_files(_TUI):
        if path == _THEME:
            continue

        for style in _named_colours_in_python(path.read_text("utf-8")):
            found[path.relative_to(_TUI).as_posix(), style] += 1

    for path in _TUI.rglob("*.tcss"):
        for style in _named_colours_in_css(path.read_text("utf-8")):
            found[path.relative_to(_TUI).as_posix(), style] += 1

    assert found == _PENDING


@pytest.mark.parametrize(
    "source",
    [
        'x = "cyan"',
        'x = "[bold yellow]STALE[/bold yellow]"',
        'x = f"[red]{n}[/]"',
        'x = Style(color="bright_black")',
        'x = "bold white on red"',
        'x = "ansi_green"',
        'DEFAULT_CSS = "Label { color: orange; }"',
    ],
)
def test_the_scan_sees_a_named_colour(source: str) -> None:
    assert _named_colours_in_python(source)


@pytest.mark.parametrize(
    "source",
    [
        'x = "bold"',
        'x = "$warning"',
        'x = "#ffa62b"',
        'x = "the light turns green"',
        'DEFAULT_CSS = "Label { color: $warning; border: tall $accent; }"',
        '"""red"""',
    ],
)
def test_the_scan_ignores_what_names_no_colour(source: str) -> None:
    assert not _named_colours_in_python(source)

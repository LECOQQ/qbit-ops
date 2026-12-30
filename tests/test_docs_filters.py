"""Keep the Filters pages and `torrents list --help` naming the same filters."""

import re
from pathlib import Path
from typing import Any

import pytest
import typer

from qbit_ops.cli.app import app

DOCS = Path(__file__).resolve().parents[1] / "docs"
FILTERS_PAGES = ["FILTERS.md", "fr/filtres.md"]

# The options of `torrents list` that choose no torrent.
NOT_FILTERS = {
    "--help",
    "--instance",
    "--limit",
    "--sort",
    "--desc",
    "--format",
}


def _list_filters() -> set[str]:
    command: Any = typer.main.get_command(app)
    params = command.commands["torrents"].commands["list"].params
    names = {name for p in params for name in (*p.opts, *p.secondary_opts)}
    return names - NOT_FILTERS


def _documented_filters(name: str) -> set[str]:
    """Return the option opening each table row of the page."""
    page = (DOCS / name).read_text(encoding="utf-8")
    return set(re.findall(r"^\| `(--[a-z-]+)", page, re.MULTILINE))


@pytest.mark.parametrize("name", FILTERS_PAGES)
def test_every_list_filter_is_on_the_filters_page(name: str) -> None:
    assert _list_filters() - _documented_filters(name) == set()


@pytest.mark.parametrize("name", FILTERS_PAGES)
def test_every_filter_on_the_page_is_a_list_filter(name: str) -> None:
    assert _documented_filters(name) - _list_filters() == set()

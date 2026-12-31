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


def _groups_of_the_help() -> dict[str, str]:
    command: Any = typer.main.get_command(app)
    params = command.commands["torrents"].commands["list"].params
    return {
        name: param.rich_help_panel
        for param in params
        for name in (*param.opts, *param.secondary_opts)
        if name not in NOT_FILTERS
    }


def _groups_of_the_page(name: str) -> dict[str, str]:
    """Each filter of the page, under the heading of its table."""
    page = (DOCS / name).read_text(encoding="utf-8")
    groups = {}
    for section in re.split(r"^#+ ", page, flags=re.MULTILINE)[1:]:
        heading = section.split("\n", 1)[0]
        for option in re.findall(r"^\| `(--[a-z-]+)", section, re.MULTILINE):
            groups[option] = heading
    return groups


def _documented_filters(name: str) -> set[str]:
    """Return the option opening each table row of the page."""
    page = (DOCS / name).read_text(encoding="utf-8")
    return set(re.findall(r"^\| `(--[a-z-]+)", page, re.MULTILINE))


@pytest.mark.parametrize("name", FILTERS_PAGES)
def test_every_list_filter_is_on_the_filters_page(name: str) -> None:
    assert _list_filters() - _documented_filters(name) == set()


def test_the_help_groups_the_filters_as_the_page_does() -> None:
    on_the_page = _groups_of_the_page("FILTERS.md")

    assert _groups_of_the_help() == {
        option: f"Filters: {heading.lower()}"
        for option, heading in on_the_page.items()
    }


@pytest.mark.parametrize("name", FILTERS_PAGES)
def test_every_filter_on_the_page_is_a_list_filter(name: str) -> None:
    assert _documented_filters(name) - _list_filters() == set()

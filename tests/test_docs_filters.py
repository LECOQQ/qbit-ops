"""Keep the Filters page and `torrents list --help` naming the same filters."""

import re
from pathlib import Path
from typing import Any

import typer

from qbit_ops.cli.app import app

FILTERS_DOC = Path(__file__).resolve().parents[1] / "docs" / "FILTERS.md"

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


def _documented_filters() -> set[str]:
    """Return the option opening each table row of the page."""
    page = FILTERS_DOC.read_text(encoding="utf-8")
    return set(re.findall(r"^\| `(--[a-z-]+)", page, re.MULTILINE))


def test_every_list_filter_is_on_the_filters_page() -> None:
    assert _list_filters() - _documented_filters() == set()


def test_every_filter_on_the_page_is_a_list_filter() -> None:
    assert _documented_filters() - _list_filters() == set()

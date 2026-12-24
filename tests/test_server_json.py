"""The MCP registry entry (`server.json`) against what the package ships.

The registry's schema is not vendored: the publisher checks the entry
against it at release time. These tests hold what only this repository
knows -- the names the entry borrows from the package, and the places
Release Please has to move.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from qbit_core.config import CONNECTION_VARIABLES

ROOT = Path(__file__).resolve().parent.parent
ENTRY = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
PACKAGE = ENTRY["packages"][0]
POETRY = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"][
    "poetry"
]


def test_the_readme_pypi_shows_claims_the_name_of_the_entry() -> None:
    readme = (ROOT / POETRY["readme"]).read_text(encoding="utf-8")

    # The registry wants the name followed by a space, a newline or `-->`.
    assert f"<!-- mcp-name: {ENTRY['name']} -->" in readme


def test_the_entry_starts_the_server_of_the_package() -> None:
    requirement, command = PACKAGE["runtimeArguments"]
    pinned = r"([a-z-]+)\[([a-z]+)\]==[0-9.]+"
    found = re.fullmatch(pinned, requirement["value"])

    assert PACKAGE["registryType"] == "pypi"
    assert PACKAGE["identifier"] == POETRY["name"]
    assert requirement["name"] == "--from"
    assert found is not None
    assert found[1] == POETRY["name"]
    assert found[2] in POETRY["extras"]
    assert POETRY["scripts"][command["value"]] == "qbit_ops.mcp.server:main"
    # Clients pass a registry base URL to uvx as a package index, which
    # https://pypi.org is not.
    assert "registryBaseUrl" not in PACKAGE


def test_the_entry_asks_for_the_variables_the_server_reads() -> None:
    declared = {
        variable["name"]: variable.get("isSecret", False)
        for variable in PACKAGE["environmentVariables"]
    }

    assert declared == {
        "QBIT_HOST": False,
        "QBIT_API_KEY": True,
        "QBIT_USER": False,
        "QBIT_PASSWORD": True,
    }
    assert set(declared) == set(CONNECTION_VARIABLES)


def _naming(value: Any, release: str, path: str = "$") -> Iterator[str]:
    """The JSONPath of every string of the entry that names `release`."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _naming(item, release, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _naming(item, release, f"{path}[{index}]")
    elif isinstance(value, str) and release in value:
        yield path


def test_release_please_moves_every_release_number_of_the_entry() -> None:
    settings = json.loads(
        (ROOT / "release-please-config.json").read_text(encoding="utf-8")
    )
    moved = [
        extra["jsonpath"]
        for extra in settings["packages"]["."]["extra-files"]
        if extra["path"] == "server.json" and extra["type"] == "json"
    ]

    assert sorted(moved) == sorted(_naming(ENTRY, POETRY["version"]))

"""Keep the Homebrew formula installable: nothing in it needs a compiler.

The formula builds each package of `qbit-ops[tui]` from source, and its
resources are only refreshed once a release is on PyPI. A dependency that
starts to need Rust or C would then fail after the release, so it is looked for
here, in the lock file each dependency update rewrites.
"""

import re
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]

# Installed by Homebrew's own formulas, which the tap's formula depends on:
# neither these packages nor what they need is built with qbit-ops.
FROM_HOMEBREW = frozenset({"pydantic"})


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _read(name: str) -> dict[str, Any]:
    return tomllib.loads((_ROOT / name).read_text(encoding="utf-8"))


def _built_by_homebrew(
    roots: Iterable[str],
    packages: dict[str, dict[str, Any]],
    provided: frozenset[str] = FROM_HOMEBREW,
) -> set[str]:
    """Every package the formula builds, those Homebrew provides aside."""
    found: set[str] = set()
    waiting = [(_canonical(name), frozenset[str]()) for name in roots]
    seen: set[tuple[str, frozenset[str]]] = set()
    while waiting:
        name, extras = entry = waiting.pop()
        if name in provided or entry in seen:
            continue
        seen.add(entry)
        found.add(name)
        package = packages[name]
        for extra in extras:
            waiting += [
                (_canonical(re.split(r"[^\w.-]", need)[0]), frozenset())
                for need in package.get("extras", {}).get(extra, [])
            ]
        for need, declared in package.get("dependencies", {}).items():
            options = declared if isinstance(declared, list) else [declared]
            for option in options:
                option = option if isinstance(option, dict) else {}
                if not option.get("optional", False):
                    waiting.append(
                        (_canonical(need), frozenset(option.get("extras", [])))
                    )
    return found


def _compiled(names: Iterable[str], packages: dict[str, dict[str, Any]]) -> set:
    """Those of `names` that publish no wheel for every platform."""
    return {
        name
        for name in names
        if not any(
            entry["file"].endswith("-none-any.whl")
            for entry in packages[name]["files"]
        )
    }


def _locked() -> dict[str, dict[str, Any]]:
    return {
        _canonical(package["name"]): package
        for package in _read("poetry.lock")["package"]
    }


def _roots() -> list[str]:
    poetry = _read("pyproject.toml")["tool"]["poetry"]
    return [
        name
        for name, declared in poetry["dependencies"].items()
        if name != "python"
        and not (isinstance(declared, dict) and declared.get("optional"))
    ] + poetry["extras"]["tui"]


def test_the_homebrew_formula_compiles_nothing() -> None:
    packages = _locked()

    built = _built_by_homebrew(_roots(), packages)

    assert {"textual", "typer", "linkify-it-py"} <= built
    assert not _compiled(built, packages), (
        "Homebrew builds these from source, and the formula has no compiler. "
        'See "Homebrew tap" in docs/DEVELOPMENT.md.'
    )


def test_a_compiled_dependency_is_found_through_the_others() -> None:
    """Without the package Homebrew provides, its Rust core is reported."""
    packages = _locked()

    built = _built_by_homebrew(_roots(), packages, provided=frozenset())

    assert _compiled(built, packages) == {"pydantic-core"}


def test_an_extra_and_a_list_of_requirements_are_followed() -> None:
    packages: dict[str, dict[str, Any]] = {
        "app": {
            "dependencies": {
                "Text_View": [
                    {"version": "1", "extras": ["links"]},
                    {"version": "2", "markers": "python_version > '3.12'"},
                ],
                "unused": {"version": "*", "optional": True},
            }
        },
        "text-view": {"extras": {"links": ["fast.links (>=1,<3)"]}},
        "fast-links": {"dependencies": {"app": "*"}},
        "unused": {},
    }

    assert _built_by_homebrew(["app"], packages) == {
        "app",
        "text-view",
        "fast-links",
    }

#!/usr/bin/env python3
"""Check that every file naming a tool version agrees with its single source.

The sources are `.python-version` (Python), `.nvmrc` (Node.js) and the
`packageManager` field of `package.json` (pnpm), plus `.poetry-version`
(Poetry). Everything else reads them,
and this script refuses what contradicts them:

1. a `pyproject.toml` whose Python lower bound is above the
   `.python-version` of its folder (or differs from it, for `==`);
2. a Dockerfile whose `python:` or `node:` base image (a `FROM` line or an
   `ARG` default) differs from the pin found in its folder or above;
3. a `package.json` whose `engines.node` names another major version than
   the `.nvmrc` of its folder or above;
4. a workflow that writes a literal `python-version`, `node-version` or a
   pnpm `version`, instead of reading the pin from its file. A matrix list of
   Python versions is the one literal allowed: it must hold the pin;
5. a `.poetry-version` that is not an exact `X.Y.Z`, or a Dockerfile or
   workflow that writes a Poetry version (`poetry==2.1`, `poetry>=2`, a
   `version:` input of `snok/install-poetry`) instead of reading that file,
   or that installs Poetry without naming any version. Comments are not read.

Only the standard library is used: the script also serves the Node stacks.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".venv-newest",
        "node_modules",
        "__pycache__",
        "dist",
        "build",
    }
)
WORKFLOW_DIRS = (".github/workflows",)

IMAGE = re.compile(
    r"^\s*(?:FROM\s+(?:--\S+\s+)?|ARG\s+\w+=)"
    r"(?P<tool>python|node):(?P<version>\d+(?:\.\d+)*)",
    re.IGNORECASE,
)
POETRY_PYTHON = re.compile(
    r'^\s*(?:python|requires-python)\s*=\s*"(?P<spec>[^"]+)"', re.MULTILINE
)
LOWER_BOUND = re.compile(r"(?:>=|\^|~=|~|==)\s*(\d+(?:\.\d+)*)")
LITERAL_KEY = re.compile(
    r"^\s*-?\s*(?P<key>python-version|node-version)\s*:\s*(?P<value>\S.*)$"
)
PNPM_VERSION = re.compile(r"^\s*version\s*:\s*\S")
PNPM_ACTION = "pnpm/action-setup"
POETRY_ACTION = "snok/install-poetry"
POETRY_LITERAL = re.compile(r"\bpoetry\s*(?:==|>=|<=|~=|!=|<|>)\s*\d")
# Up to the end of one command: `pip install x && poetry install` is fine.
POETRY_UNPINNED = re.compile(
    r"\binstall\.python-poetry\.org\b"
    r"|\b(?:pipx|pip3?|uv tool)\s+(?:install|run)\b[^;&|]*"
    r"\s[\"']?poetry[\"']?(?=\s|$)"
)
COMMENT = re.compile(r"(?:^|\s)#.*")
POETRY_EXACT = re.compile(r"^\d+\.\d+\.\d+$")


def _files(root: Path, name_matches: str) -> list[Path]:
    """Files under ``root`` whose name matches, outside the skipped folders."""
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.match(name_matches)
        and not SKIPPED_DIRS.intersection(path.relative_to(root).parts)
    )


def _components(version: str) -> list[str]:
    return version.strip().lstrip("v").split(".")


def _agree(left: str, right: str) -> bool:
    """One version is a prefix of the other: ``3.14`` agrees with ``3.14.2``."""
    a, b = _components(left), _components(right)
    shortest = min(len(a), len(b))
    return a[:shortest] == b[:shortest]


def _pin(start: Path, name: str, root: Path) -> tuple[Path, str] | None:
    """Nearest ``name`` file in ``start`` or one of its parents up to root."""
    for folder in (start, *start.parents):
        candidate = folder / name
        if candidate.is_file():
            return candidate, candidate.read_text(encoding="utf-8").strip()
        if folder == root:
            break
    return None


def _at_most(bound: str, pin: str) -> bool:
    """``bound`` is not above ``pin``, compared on the components both name."""
    a = [int(part) for part in _components(bound)]
    b = [int(part) for part in _components(pin)]
    shortest = min(len(a), len(b))
    return a[:shortest] <= b[:shortest]


def check_pyproject(root: Path) -> list[str]:
    """The Python lower bound of each pyproject is not above its pin.

    A project may support older Pythons than the one it runs: the Renovate
    pull request that moves ``.python-version`` and the image to a newer
    minor leaves the lower bound of ``pyproject.toml`` alone. A bound above
    the pin is a project that cannot run under its own pin, and an exact
    ``==`` bound must be the pin.
    """
    problems: list[str] = []
    for pyproject in _files(root, "pyproject.toml"):
        pin = _pin(pyproject.parent, ".python-version", root)
        found = POETRY_PYTHON.search(pyproject.read_text(encoding="utf-8"))
        if pin is None or found is None:
            continue
        bound = LOWER_BOUND.search(found.group("spec"))
        if not bound:
            continue
        exact = found.group("spec").lstrip().startswith("==")
        if exact and not _agree(bound.group(1), pin[1]):
            reason = "differs from"
        elif not exact and not _at_most(bound.group(1), pin[1]):
            reason = "is above"
        else:
            continue
        problems.append(
            f"{pyproject.relative_to(root)}: Python {found.group('spec')}"
            f" {reason} .python-version ({pin[1]})"
        )
    return problems


def check_dockerfiles(root: Path) -> list[str]:
    """Every ``python:`` and ``node:`` base image follows its pin."""
    problems: list[str] = []
    names = {"python": ".python-version", "node": ".nvmrc"}
    for dockerfile in (
        *_files(root, "Dockerfile*"),
        *_files(root, "*.Dockerfile"),
    ):
        for number, line in enumerate(
            dockerfile.read_text(encoding="utf-8").splitlines(), start=1
        ):
            image = IMAGE.match(line)
            if image is None:
                continue
            tool, version = image.group("tool").lower(), image.group("version")
            pin = _pin(dockerfile.parent, names[tool], root)
            where = f"{dockerfile.relative_to(root)}:{number}"
            if pin is None:
                problems.append(
                    f"{where}: {tool}:{version} has no {names[tool]} to follow"
                )
            elif not _agree(version, pin[1]):
                problems.append(
                    f"{where}: {tool}:{version} contradicts {names[tool]}"
                    f" ({pin[1]})"
                )
    return problems


def check_engines(root: Path) -> list[str]:
    """``engines.node`` names the major version of the nearest ``.nvmrc``."""
    problems: list[str] = []
    for manifest in _files(root, "package.json"):
        pin = _pin(manifest.parent, ".nvmrc", root)
        try:
            engines = json.loads(manifest.read_text(encoding="utf-8")).get(
                "engines", {}
            )
        except json.JSONDecodeError:
            problems.append(f"{manifest.relative_to(root)}: invalid JSON")
            continue
        spec = engines.get("node") if isinstance(engines, dict) else None
        bound = LOWER_BOUND.search(spec) if isinstance(spec, str) else None
        if (
            pin
            and bound
            and _components(bound.group(1))[0] != _components(pin[1])[0]
        ):
            problems.append(
                f"{manifest.relative_to(root)}: engines.node {spec} contradicts"
                f" .nvmrc ({pin[1]})"
            )
    return problems


def _matrix_problem(root: Path, value: str, where: str) -> str | None:
    """A Python matrix list that omits the version of ``.python-version``."""
    listed = re.findall(r"\d+(?:\.\d+)*", value)
    pins = [
        path.read_text(encoding="utf-8").strip()
        for path in _files(root, ".python-version")
    ]
    if not pins or any(_agree(v, p) for v in listed for p in pins):
        return None
    return (
        f"{where}: Python matrix omits the .python-version pin ({pins[0]});"
        " add it to the list"
    )


def check_workflows(root: Path) -> list[str]:
    """No workflow writes a literal Python, Node.js or pnpm version."""
    problems: list[str] = []
    for folder in WORKFLOW_DIRS:
        for workflow in sorted((root / folder).glob("*.y*ml")):
            lines = workflow.read_text(encoding="utf-8").splitlines()
            where = str(workflow.relative_to(root))
            for number, line in enumerate(lines, start=1):
                literal = LITERAL_KEY.match(line)
                if (
                    literal
                    and literal.group("key") == "python-version"
                    and literal.group("value").startswith("[")
                ):
                    problem = _matrix_problem(
                        root, literal.group("value"), f"{where}:{number}"
                    )
                    if problem:
                        problems.append(problem)
                elif literal and not literal.group("value").startswith("${{"):
                    problems.append(
                        f"{where}:{number}: literal {literal.group('key')}"
                        f" {literal.group('value')}; read the pin from its file"
                    )
                if PNPM_ACTION in line:
                    problems.extend(_pnpm_version(lines, number, where))
    return problems


def _version_lines(lines: list[str], uses_number: int) -> list[int]:
    """Line numbers of the ``version`` input in the step of an action."""
    uses = lines[uses_number - 1]
    indent = len(uses) - len(uses.lstrip(" -"))
    found: list[int] = []
    for offset, line in enumerate(lines[uses_number:], start=uses_number + 1):
        if line.strip() and len(line) - len(line.lstrip(" ")) < indent:
            break
        if (
            PNPM_VERSION.match(line)
            and len(line) - len(line.lstrip(" ")) > indent
        ):
            found.append(offset)
    return found


def _literal_version_lines(lines: list[str], uses_number: int) -> list[int]:
    return [
        offset
        for offset in _version_lines(lines, uses_number)
        if not lines[offset - 1].split(":", 1)[1].strip().startswith("${{")
    ]


def _pnpm_version(lines: list[str], uses_number: int, where: str) -> list[str]:
    """A ``version`` input in the step that runs the pnpm setup action."""
    return [
        f"{where}:{offset}: pnpm version in a workflow; the pin is"
        " packageManager"
        for offset in _literal_version_lines(lines, uses_number)
    ]


def check_poetry(root: Path) -> list[str]:
    """``.poetry-version`` is exact and nothing else names a Poetry version."""
    problems: list[str] = []
    for pin in _files(root, ".poetry-version"):
        if not POETRY_EXACT.match(pin.read_text(encoding="utf-8").strip()):
            problems.append(
                f"{pin.relative_to(root)}: the Poetry pin must be an exact"
                " X.Y.Z version"
            )
    carriers = [
        *_files(root, "Dockerfile*"),
        *_files(root, "*.Dockerfile"),
        *(
            path
            for folder in WORKFLOW_DIRS
            for path in sorted((root / folder).glob("*.y*ml"))
        ),
    ]
    for path in carriers:
        lines = [
            COMMENT.sub("", line)
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        for number, line in enumerate(lines, start=1):
            where = f"{path.relative_to(root)}:{number}"
            if POETRY_LITERAL.search(line):
                problems.append(
                    f"{where}: a Poetry version is written here; the pin is"
                    " .poetry-version"
                )
            elif (
                POETRY_UNPINNED.search(line) and ".poetry-version" not in line
            ) or (POETRY_ACTION in line and not _version_lines(lines, number)):
                problems.append(
                    f"{where}: Poetry is installed with no version; read"
                    " .poetry-version"
                )
            elif POETRY_ACTION in line:
                problems.extend(
                    f"{path.relative_to(root)}:{offset}: a Poetry version is"
                    " written here; the pin is .poetry-version"
                    for offset in _literal_version_lines(lines, number)
                )
    return problems


def check(root: Path) -> list[str]:
    """Every disagreement found under ``root``."""
    return [
        *check_pyproject(root),
        *check_dockerfiles(root),
        *check_engines(root),
        *check_workflows(root),
        *check_poetry(root),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Project root to check (default: this project).",
    )
    problems = check(parser.parse_args(argv).root)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"{len(problems)} tool version disagreement(s).", file=sys.stderr)
        return 1
    print("OK: tool versions agree with their single source.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

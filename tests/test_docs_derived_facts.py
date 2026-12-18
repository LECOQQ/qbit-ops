"""Keep the doc tables that restate a fact of the repository equal to it.

Only table rows are parsed, never the prose around them: the pytest
marker table of `docs/DEVELOPMENT.md` against `pyproject.toml`, and the
`test_matrix_*.py` rows of `tests/integration/README.md` against the
folder.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent
MARKER_ROW = re.compile(r"^\| `(?P<name>[a-z_]+)` \|", re.MULTILINE)
MATRIX_ROW = re.compile(r"^\| `(?P<name>test_matrix_\w+\.py)` \|", re.MULTILINE)


def _documented_markers() -> set[str]:
    text = (ROOT / "docs" / "DEVELOPMENT.md").read_text(encoding="utf-8")
    section = text.split("## Pytest markers", 1)[1]
    return {match["name"] for match in MARKER_ROW.finditer(section)}


def _declared_markers() -> set[str]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    declared = pyproject["tool"]["pytest"]["ini_options"]["markers"]
    return {line.split(":", 1)[0].strip() for line in declared}


def test_marker_table_lists_every_marker_pyproject_declares() -> None:
    declared = _declared_markers()
    assert declared, "pyproject declares no marker: the parser is blind"
    assert _documented_markers() == declared


def test_integration_readme_lists_every_matrix_test_file() -> None:
    text = (ROOT / "tests" / "integration" / "README.md").read_text("utf-8")
    listed = {match["name"] for match in MATRIX_ROW.finditer(text)}
    matrix_dir = ROOT / "tests" / "integration"
    on_disk = {path.name for path in matrix_dir.glob("test_matrix_*.py")}
    assert on_disk, "no test_matrix_*.py on disk: the glob is blind"
    assert listed == on_disk

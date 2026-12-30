"""Static guarantees for the TUI package layout: who may start a worker,
and which modules may name the TUI.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import qbit_ops
import qbit_ops.tui
from tests.support import production_python_files

pytestmark = pytest.mark.tui

APP_PACKAGE_DIR = Path(qbit_ops.__file__).parent
TUI_PACKAGE_DIR = Path(qbit_ops.tui.__file__).parent


def _run_worker_call_sites() -> list[Path]:
    """Files under `tui/` containing a `self.run_worker(...)` call."""
    sites = []
    for path in production_python_files(TUI_PACKAGE_DIR):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "run_worker"
            ):
                sites.append(path)
                break
    return sites


def test_only_the_applications_dispatch_workers() -> None:
    """Worker ownership stays unambiguous: no page or window starts a
    worker of its own.
    """
    sites = _run_worker_call_sites()
    assert sites, "expected at least one run_worker call site under tui/"
    assert sites == [
        TUI_PACKAGE_DIR / "app.py",
        TUI_PACKAGE_DIR / "canvas" / "app.py",
    ]


def test_no_application_module_imports_qbit_ops_tui() -> None:
    """Only `qbit_ops.cli.commands.tui` (deferred, inside the command
    body) and `qbit_ops.tui` itself may ever reference `qbit_ops.tui` --
    every other production module must stay ignorant of the TUI layer.
    """
    checked = 0
    for path in production_python_files(APP_PACKAGE_DIR):
        if TUI_PACKAGE_DIR in path.parents or path == TUI_PACKAGE_DIR:
            continue
        if path == APP_PACKAGE_DIR / "cli" / "commands" / "tui.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not (
                        alias.name == "qbit_ops.tui"
                        or alias.name.startswith("qbit_ops.tui.")
                    ), f"{path} imports {alias.name} at module level"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not (
                    node.module == "qbit_ops.tui"
                    or node.module.startswith("qbit_ops.tui.")
                ), f"{path} imports from {node.module} at module level"
        checked += 1
    assert checked > 5, "expected to scan more than a handful of files"

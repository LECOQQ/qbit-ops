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


def test_only_the_application_dispatches_workers() -> None:
    """Worker ownership stays unambiguous: no page or window starts a
    worker of its own.
    """
    sites = _run_worker_call_sites()
    assert sites, "expected at least one run_worker call site under tui/"
    assert sites == [TUI_PACKAGE_DIR / "canvas" / "app.py"]


#: What sends a change, lent the client by the controller.
_SENDING = {"mutations.py", "backup.py"}


def _taken_from(path: Path, owner: str) -> set[str]:
    """Every attribute `path` reads of what it calls `owner`."""
    return {
        node.attr
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute)
        and ast.unparse(node.value).rpartition(".")[2].strip("_") == owner
    }


def test_what_sends_a_change_takes_nothing_private_from_the_controller() -> (
    None
):
    for name in _SENDING:
        taken = _taken_from(TUI_PACKAGE_DIR / name, "controller")
        assert "remote_operation" in taken
        assert not {one for one in taken if one.startswith("_")}, name


def test_only_the_state_and_what_sends_borrow_the_client() -> None:
    """A page or a window asks the controller, never qBittorrent."""
    borrowing = {
        path.relative_to(TUI_PACKAGE_DIR).as_posix()
        for path in production_python_files(TUI_PACKAGE_DIR)
        if any(
            isinstance(node, ast.Attribute) and node.attr == "remote_operation"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    }
    assert borrowing == {"state.py", *_SENDING}


#: What a page writes by `spelled` alone: an instance, a folder, a source.
_NOT_TORRENTS = {
    *("each", "member", "one", "typed", "_owners[key]"),
    *("folder", "self", "source"),
}


def test_every_page_writes_a_torrent_name_by_torrent_name() -> None:
    """`torrent_name` hides an announce key, `spelled` does not."""
    raw = []
    for path in production_python_files(TUI_PACKAGE_DIR / "canvas"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and ast.unparse(node.func) == "spelled"
                and isinstance(named := node.args[0], ast.Attribute)
                and named.attr in ("name", "subject", "identity")
                and ast.unparse(named.value).rpartition(".")[2]
                not in _NOT_TORRENTS
            ):
                raw.append(f"{path.name}: {ast.unparse(node)}")

    assert raw == []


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

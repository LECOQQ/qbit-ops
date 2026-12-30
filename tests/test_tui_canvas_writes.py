"""Who writes the configuration behind the interface.

The connection window, the path pair of Find files and the preferences of
Settings write through the shared modules: the file mode, the lines kept
and the precedence warning live there, once.
"""

from __future__ import annotations

import ast
from pathlib import Path

import qbit_ops.connecting
import qbit_ops.tui
from tests.support import production_python_files

_TUI = Path(qbit_ops.tui.__file__).parent
#: The one function that writes a connection to a configuration file.
_WRITER = "write_connection_env_file"
#: The ways a module puts bytes on disk itself.
_WRITES_ITSELF = {"open", "write_text", "write_bytes", "mkdir"}
#: The module of the previous interface, which still calls the writer.
_PREVIOUS = _TUI / "app.py"


def _imported(tree: ast.Module) -> set[tuple[str, str]]:
    return {
        (node.module or "", alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }


def _named(tree: ast.Module) -> set[str]:
    """Every name and attribute called, whatever it was reached through."""
    calls = (node.func for node in ast.walk(tree) if isinstance(node, ast.Call))
    return {
        func.id if isinstance(func, ast.Name) else func.attr
        for func in calls
        if isinstance(func, (ast.Name, ast.Attribute))
    }


def test_no_module_of_the_interface_writes_the_configuration_itself() -> None:
    modules = {
        path: ast.parse(path.read_text(encoding="utf-8"))
        for path in production_python_files(_TUI)
        if path != _PREVIOUS
    }
    # The scan reads the window that saves, and the writer goes by this name
    # where it is used: neither claim below can pass on an empty search.
    window = modules[_TUI / "canvas" / "windows" / "connection.py"]
    assert ("qbit_ops.connecting", "save_tried") in _imported(window)
    shared = Path(qbit_ops.connecting.__file__).read_text(encoding="utf-8")
    assert _WRITER in _named(ast.parse(shared))

    offenders = {
        str(path.relative_to(_TUI)): sorted(found)
        for path, tree in modules.items()
        if (
            found := (_named(tree) & (_WRITES_ITSELF | {_WRITER}))
            | {name for _, name in _imported(tree) if name == _WRITER}
        )
    }
    assert not offenders

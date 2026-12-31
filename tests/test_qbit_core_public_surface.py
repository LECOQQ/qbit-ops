"""Hold `docs/LIBRARY.md`, the promise made to a consumer of `qbit_core`,
to the modules it describes.

A module's `__all__` says what `qbit_ops` may import from it; the page says
which of those names another project may.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
from collections import defaultdict
from pathlib import Path
from types import FunctionType

import qbit_core
import qbit_ops
from tests.support import production_python_files

CORE_PACKAGE_DIR = Path(qbit_core.__file__).parent
APP_PACKAGE_DIR = Path(qbit_ops.__file__).parent
WHEEL_TEST_FILE = Path(__file__).parent / "test_qbit_core_isolated_wheel.py"
LIBRARY_PAGE = Path(__file__).parent.parent / "docs" / "LIBRARY.md"

# A type in the signature of a listed function that the page leaves out.
_UNLISTED_TYPES = {
    "ListedHash": "the `listed` parameter serves `--hashes-from` alone",
    "NotHardlinked": "`not_hardlinked` serves `--not-hardlinked` alone",
    "TrackerStatusReport": "`on_unread` serves a note of the command alone",
    "_SettingsRestorer": "the two listed settings protocols at once",
}


def _qbit_core_module_names() -> list[str]:
    names = [qbit_core.__name__]
    for module_info in pkgutil.walk_packages(
        qbit_core.__path__, prefix=f"{qbit_core.__name__}."
    ):
        names.append(module_info.name)
    return sorted(names)


def _imports_from_qbit_core(source: str) -> dict[str, set[str]]:
    """Map each `qbit_core*` module imported-from to the names taken."""
    found: dict[str, set[str]] = defaultdict(set)
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (
                node.module == "qbit_core"
                or node.module.startswith("qbit_core.")
            )
        ):
            found[node.module].update(alias.name for alias in node.names)
    return found


def _qbit_ops_consumption() -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for path in production_python_files(APP_PACKAGE_DIR):
        for module, names in _imports_from_qbit_core(
            path.read_text(encoding="utf-8")
        ).items():
            found[module] |= names
    return found


def _waitarr_wheel_consumption() -> dict[str, set[str]]:
    """The embedded smoke script `test_qbit_core_isolated_wheel.py` runs
    against a `qbit_core`-only wheel -- the one external, Waitarr-facing
    contract this repo already exercises for real."""
    tree = ast.parse(WHEEL_TEST_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "_CONSUMER_SMOKE_SCRIPT"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    return _imports_from_qbit_core(node.value.value)
    raise AssertionError(
        f"{WHEEL_TEST_FILE} no longer defines _CONSUMER_SMOKE_SCRIPT as a "
        "plain string constant -- update this gate's extraction."
    )


def _listed_names() -> dict[str, set[str]]:
    """The names each row of the library page promises, by module."""
    rows = re.findall(
        r"^\| `(qbit_core[\w.]*)` \| (.+) \|$",
        LIBRARY_PAGE.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    listed = {module: set(re.findall(r"`(\w+)`", row)) for module, row in rows}
    assert listed["qbit_core"] and all(listed.values())
    return listed


def _core_types_of(function: FunctionType) -> set[str]:
    """The names of `qbit_core` in the annotations of `function`, a literal
    alias included."""
    declared = {
        name
        for module_name in _qbit_core_module_names()
        for name in getattr(importlib.import_module(module_name), "__all__", ())
    }
    (tree,) = ast.parse(inspect.getsource(function)).body
    assert isinstance(tree, ast.FunctionDef)
    # The defaults are values, not types.
    annotations = [
        node.annotation
        for node in ast.walk(tree.args)
        if isinstance(node, ast.arg) and node.annotation is not None
    ]
    if tree.returns is not None:
        annotations.append(tree.returns)
    return {
        name
        for annotation in annotations
        for name in re.findall(r"[^\W\d]\w*", ast.unparse(annotation))
        if name in declared
        or getattr(function.__globals__.get(name), "__module__", "").startswith(
            "qbit_core"
        )
    }


def test_every_declared_all_entry_exists_on_its_module() -> None:
    for module_name in _qbit_core_module_names():
        module = importlib.import_module(module_name)
        declared = getattr(module, "__all__", None)
        if declared is None:
            continue
        missing = [name for name in declared if not hasattr(module, name)]
        assert not missing, f"{module_name}.__all__ names missing: {missing}"


def test_qbit_ops_and_waitarr_only_use_the_declared_surface() -> None:
    consumption: dict[str, set[str]] = defaultdict(set)
    for module, names in _qbit_ops_consumption().items():
        consumption[module] |= names
    for module, names in _waitarr_wheel_consumption().items():
        consumption[module] |= names

    violations: dict[str, set[str]] = {}
    for module_name, used_names in consumption.items():
        module = importlib.import_module(module_name)
        declared = getattr(module, "__all__", None)
        if declared is None:
            # No declared surface yet for this module -- not this
            # gate's job to force one into existence; see the
            # completeness check below for that.
            continue
        undeclared = used_names - set(declared)
        if undeclared:
            violations[module_name] = undeclared

    assert not violations, (
        "qbit_ops or the Waitarr wheel test import names not covered by "
        f"the module's declared __all__: {violations}"
    )


def test_the_library_page_lists_only_names_their_module_declares() -> None:
    gone = {
        module: sorted(names - set(importlib.import_module(module).__all__))
        for module, names in _listed_names().items()
    }

    assert {module: names for module, names in gone.items() if names} == {}


def test_a_listed_function_takes_and_returns_listed_types() -> None:
    listed = _listed_names()
    known = set().union(*listed.values())
    unlisted: dict[str, set[str]] = defaultdict(set)
    for module_name, names in listed.items():
        module = importlib.import_module(module_name)
        for name in names:
            function = getattr(module, name)
            if inspect.isfunction(function):
                for type_name in _core_types_of(function) - known:
                    unlisted[type_name].add(name)

    # An unlisted type is one more name on the page, or an entry of
    # `_UNLISTED_TYPES` with its reason.
    assert unlisted.keys() == _UNLISTED_TYPES.keys(), dict(unlisted)


def test_the_wheel_consumer_only_uses_what_the_library_page_lists() -> None:
    listed = _listed_names()
    unlisted = {
        module: names - listed.get(module, set())
        for module, names in _waitarr_wheel_consumption().items()
    }

    assert {module: names for module, names in unlisted.items() if names} == {}


def test_every_consumed_module_declares_a_surface() -> None:
    """A module `qbit_ops` or the Waitarr wheel test actually imports
    from must declare `__all__` -- otherwise a real dependency exists
    with no explicit contract behind it, exactly the gap this file
    closes."""
    consumption: dict[str, set[str]] = defaultdict(set)
    for module, names in _qbit_ops_consumption().items():
        consumption[module] |= names
    for module, names in _waitarr_wheel_consumption().items():
        consumption[module] |= names

    undeclared_modules = []
    for module_name in consumption:
        module = importlib.import_module(module_name)
        if getattr(module, "__all__", None) is None:
            undeclared_modules.append(module_name)

    assert not undeclared_modules, (
        "modules with a real cross-package consumer but no declared "
        f"__all__: {sorted(undeclared_modules)}"
    )

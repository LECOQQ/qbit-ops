"""Enforce the `cli/` package's structural boundaries."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest
import typer

import qbit_ops
from qbit_ops.cli.app import app as canonical_app
from qbit_ops.cli.commands import (
    backup,
    connection,
    doctor,
    explain,
    history,
    status,
    torrents,
    trackers,
    tui,
    version,
)
from tests.support import all_imported_modules, production_python_files

PACKAGE_DIR = Path(qbit_ops.__file__).parent
CLI_DIR = PACKAGE_DIR / "cli"
REPO_ROOT = Path(__file__).resolve().parent.parent


# Exactly one canonical root Typer app.


def test_cli_dir_defines_exactly_one_typer_app_with_add_completion() -> None:
    """Only `cli/app.py` may construct the root Typer application."""
    root_app_files: list[str] = []
    for path in production_python_files(CLI_DIR):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "Typer"
            ):
                continue
            has_add_completion = any(
                kw.arg == "add_completion" for kw in node.keywords
            )
            if has_add_completion:
                root_app_files.append(str(path))

    assert root_app_files == [str(CLI_DIR / "app.py")], root_app_files


def test_canonical_app_object_is_a_typer_instance() -> None:

    assert isinstance(canonical_app, typer.Typer)


# Every existing command group is registered exactly once.


def test_every_command_group_sub_app_is_registered_on_the_root_app() -> None:

    expected_sub_apps = {
        "connection": connection.connection_app,
        "backup": backup.backup_app,
        "torrents": torrents.torrents_app,
        "trackers": trackers.trackers_app,
        "explain": explain.explain_app,
        "history": history.history_app,
    }

    registered_by_name: dict[str, list[typer.Typer]] = {}
    for group in canonical_app.registered_groups:
        assert group.name is not None
        assert group.typer_instance is not None
        registered_by_name.setdefault(group.name, []).append(
            group.typer_instance
        )

    for name, sub_app in expected_sub_apps.items():
        instances = registered_by_name.get(name, [])
        assert len(instances) == 1, (
            name,
            "expected exactly one registration",
            instances,
        )
        assert instances[0] is sub_app


def test_every_root_level_command_is_registered_exactly_once() -> None:

    names = []
    for command in canonical_app.registered_commands:
        assert command.callback is not None
        names.append(
            command.name or command.callback.__name__.replace("_", "-")
        )
    for expected in ("status", "doctor", "tui", "version"):
        assert names.count(expected) == 1, (expected, names)


def test_command_modules_expose_the_registration_pattern_advertised() -> None:

    assert callable(status.register)
    assert callable(doctor.register)
    assert callable(tui.register)
    assert callable(version.register)
    assert isinstance(connection.connection_app, typer.Typer)
    assert isinstance(backup.backup_app, typer.Typer)
    assert isinstance(torrents.torrents_app, typer.Typer)
    assert isinstance(trackers.trackers_app, typer.Typer)
    assert isinstance(explain.explain_app, typer.Typer)


# Application modules never import cli.


def test_no_application_module_outside_cli_and_tui_imports_cli() -> None:
    """`cli` -> application modules is the only allowed import direction."""
    files = [
        path
        for path in production_python_files(PACKAGE_DIR)
        if CLI_DIR not in path.parents and path.parent != CLI_DIR
    ]
    assert files
    assert any(path.name == "app_services.py" for path in files), (
        "expected qbit_ops/app_services.py to be part of the scanned set -- "
        "an empty or wrong scan would make this test vacuously pass"
    )

    offenders: dict[str, set[str]] = {}
    for path in files:
        modules = all_imported_modules(path.read_text(encoding="utf-8"))
        leaked = {
            module
            for module in modules
            if module == "qbit_ops.cli" or module.startswith("qbit_ops.cli.")
        }
        if leaked:
            offenders[str(path)] = leaked

    assert not offenders, f"non-cli modules importing qbit_ops.cli: {offenders}"


def test_cli_app_module_never_imported_by_command_modules() -> None:

    offenders: dict[str, set[str]] = {}
    for path in production_python_files(CLI_DIR / "commands"):
        modules = all_imported_modules(path.read_text(encoding="utf-8"))
        leaked = {module for module in modules if module == "qbit_ops.cli.app"}
        if leaked:
            offenders[str(path)] = leaked

    assert not offenders, offenders


# The shared client/config/progress toggles must stay reachable through
# exactly one module-attribute path each: a `from ... import name` copy
# would silently stop responding to `monkeypatch.setattr(module, ...)`.

_ERROR_BOUNDARY_SEAM_NAMES = {"create_qbit_client", "load_qbit_config"}
_RENDERING_SEAM_NAMES = {
    "is_interactive_terminal",
    "transient_spinner",
    "transient_progress",
    "live_status_display",
    "progress_enabled",
}


def _from_imports_by_module(source: str) -> dict[str, set[str]]:
    tree = ast.parse(source)
    imports: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.setdefault(node.module, set()).update(
                alias.name for alias in node.names
            )
    return imports


def test_no_cli_module_copies_the_client_config_seam_by_bare_import() -> None:
    """Every consumer must call `error_boundary.create_qbit_client()` as a
    module-attribute access, not a bare `from ... import`."""
    offenders: dict[str, set[str]] = {}
    for path in production_python_files(CLI_DIR):
        if path == CLI_DIR / "error_boundary.py":
            continue
        imports = _from_imports_by_module(path.read_text(encoding="utf-8"))
        leaked = imports.get("qbit_ops.cli.error_boundary", set()) & (
            _ERROR_BOUNDARY_SEAM_NAMES
        )
        if leaked:
            offenders[str(path)] = leaked

    assert not offenders, offenders


def test_no_cli_module_copies_the_progress_seam_by_bare_import() -> None:
    """Every consumer must call `rendering.is_interactive_terminal()` etc.
    as a module-attribute access, not a bare `from ... import`."""
    offenders: dict[str, set[str]] = {}
    for path in production_python_files(CLI_DIR):
        if path == CLI_DIR / "rendering.py":
            continue
        imports = _from_imports_by_module(path.read_text(encoding="utf-8"))
        leaked = imports.get("qbit_ops.cli.rendering", set()) & (
            _RENDERING_SEAM_NAMES
        )
        if leaked:
            offenders[str(path)] = leaked

    assert not offenders, offenders


def test_error_boundary_owns_create_qbit_client_by_a_single_import() -> None:
    """Guards against the negative test above passing vacuously."""
    imports = _from_imports_by_module(
        (CLI_DIR / "error_boundary.py").read_text(encoding="utf-8")
    )
    assert "create_qbit_client" in imports.get("qbit_ops.app_services", set())


# No stale reference to the removed main.py/ui.py.


def test_main_and_ui_modules_no_longer_exist() -> None:

    assert not (PACKAGE_DIR / "main.py").exists()
    assert not (PACKAGE_DIR / "ui.py").exists()


def test_no_tracked_source_file_still_imports_qbit_ops_main_or_ui() -> None:

    offenders: dict[str, set[str]] = {}
    for root in (PACKAGE_DIR, REPO_ROOT / "tests"):
        for path in production_python_files(root):
            modules = all_imported_modules(path.read_text(encoding="utf-8"))
            leaked = {
                module
                for module in modules
                if module in ("qbit_ops.main", "qbit_ops.ui")
            }
            if leaked:
                offenders[str(path)] = leaked

    assert not offenders, offenders


def test_rendering_module_is_the_sole_definition_of_print_table() -> None:

    defining_files: list[str] = []
    for path in production_python_files(PACKAGE_DIR):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "print_table":
                defining_files.append(str(path))

    assert defining_files == [str(CLI_DIR / "rendering.py")]


# Isolated wheel installation runs `qbit-ops --help`.


def test_qbit_ops_help_works_from_a_built_wheel(tmp_path: Path) -> None:
    """The packaged wheel's `qbit-ops --help` must work with nothing else
    on disk: no repository checkout, no `tests/` directory, no Docker."""
    if shutil.which("poetry") is None:
        pytest.skip("poetry CLI not on PATH")

    wheel_dir = tmp_path / "wheel"
    wheel_dir.mkdir()
    subprocess.run(
        ["poetry", "build", "--format", "wheel", "--output", str(wheel_dir)],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    wheels = list(wheel_dir.glob("*.whl"))
    assert len(wheels) == 1, wheels

    extracted = tmp_path / "site-packages"
    extracted.mkdir()
    with zipfile.ZipFile(wheels[0]) as archive:
        for name in archive.namelist():
            if name.startswith("qbit_ops/"):
                archive.extract(name, extracted)

    assert (extracted / "qbit_ops" / "cli" / "app.py").exists()
    assert not (extracted / "qbit_ops" / "main.py").exists()
    assert not (extracted / "qbit_ops" / "ui.py").exists()
    assert not (extracted / "tests").exists()

    outside_repo_cwd = tmp_path / "outside_repo_cwd"
    outside_repo_cwd.mkdir()

    env = dict(os.environ)
    env["PYTHONPATH"] = str(extracted)
    smoke_script = (
        "from typer.testing import CliRunner\n"
        "from qbit_ops.cli.app import app\n"
        "result = CliRunner().invoke(app, ['--help'])\n"
        "assert result.exit_code == 0, result.output\n"
        "assert 'Administer qBittorrent' in result.output\n"
        "print('OK')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", smoke_script],
        cwd=outside_repo_cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "OK" in result.stdout


# Every terminal write takes a form the guard can read; anything else is
# refused. Text is printed literally on a Rich console (`literal(...)`),
# and control characters are made visible on a plain line.
#
# The libraries that write to a terminal are closed by their imports:
# `cli/` takes from them the names below and nothing else. A new name is
# added here together with the guard case that reads its writes.

_RICH_IMPORTS = {
    "rich.cells": {"cell_len"},
    "rich.console": {"Console", "Group", "RenderableType"},
    "rich.live": {"Live"},
    "rich.progress": {
        "BarColumn",
        "MofNCompleteColumn",
        "Progress",
        "SpinnerColumn",
        "TextColumn",
        "TimeElapsedColumn",
    },
    "rich.prompt": {"Confirm", "Prompt"},
    "rich.segment": {"Segment"},
    "rich.table": {"Table"},
    "rich.text": {"Text"},
}
# The two bases `usage_errors.py` subclasses, and what builds the one
# option every command takes without a second application: importing them
# writes nothing, and a call on them is read like any other.
_TYPER_IMPORTS = {
    "typer.core": {"TyperCommand", "TyperGroup"},
    "typer.main": {"get_command_from_info"},
    "typer.models": {"CommandInfo"},
}
# What `cli/` reads on a library imported whole.
_LIBRARY_ATTRIBUTES: dict[str, set[str]] = {
    "typer": {
        "Argument",
        "BadParameter",
        "Context",
        "Exit",
        "Option",
        "Typer",
        "echo",
    },
    "click": set(),
}
# Apart from the rich names above, nothing is taken by name from these
# modules; only those of _WHOLE_IMPORTS are imported whole.
_CLOSED_MODULES = frozenset(
    "rich typer click sys os builtins importlib logging getpass "
    "warnings".split()
)
_WHOLE_IMPORTS = frozenset({"os", "sys", "typer"})
# Names no module of qbit-ops passes on to another.
_LIBRARY_NAMES = frozenset().union(
    {"rich", "typer", "click", "sys"},
    *_RICH_IMPORTS.values(),
    *_TYPER_IMPORTS.values(),
)
# Calls that write their text to stderr as it is when the command ends.
_ENDINGS = frozenset(
    {"typer.BadParameter", "typer.Exit", "sys.exit", "SystemExit"}
)

_WRITER_METHODS = frozenset(
    "print echo secho ask input status log rule out print_json print_exception "
    "write writelines add_task add_row add_column update track".split()
)
_WRITER_NAMES = frozenset(
    "print input Console Table TextColumn Group Live Progress".split()
)
# Attribute names that are a write wherever they appear, even uncalled.
_WRITE_ONLY_ATTRIBUTES = frozenset(
    "print echo secho ask write writelines print_json print_exception".split()
)
_CONSOLES = frozenset({"console", "err_console"})
_RECEIVER_ONLY = frozenset(
    {"typer", "click", "sys", "rich", "Confirm", "Prompt"}
)
_BUILDERS = frozenset(
    {
        "_build_summary_table",
        "build_status_renderable",
        "build_torrent_stats_renderable",
    }
)
_COLUMNS = frozenset(
    "SpinnerColumn TextColumn BarColumn MofNCompleteColumn "
    "TimeElapsedColumn".split()
)
_TRUSTED_NAMES = frozenset(
    {"literal", "Text", "make_control_characters_visible"}
)
# (file, function, call): the writes no general form covers, and why.
_EXACT_WRITES = {
    (
        "app.py",
        "_print_version",
        "typer.echo(_project_identity())",
    ): "the name and version qbit-ops ships",
    (
        "app.py",
        "main",
        "typer.echo(_project_identity())",
    ): "the name and version qbit-ops ships",
    (
        "help_text.py",
        "_help_then_epilog",
        "formatter.write(f'\\n{epilog}\\n')",
    ): "the examples qbit-ops ships: `write_text` would cut a command",
    (
        "rendering.py",
        "print_csv_rows",
        "typer.echo(buffer.getvalue(), nl=False, color=True)",
    ): "CSV is machine output: cells are made visible on a terminal only",
    (
        "rendering.py",
        "print_error",
        "err_console.print(Text.assemble(('✗ ERROR', 'bold red'), ' ', "
        "literal(sanitize_tracker_text(message), "
        "keep_layout=keep_layout)))",
    ): "a message qbit-ops composes keeps its own line breaks",
    (
        "rendering.py",
        "print",
        "super().print(*objects, **options)",
    ): "where every admitted print ends, its long message folded",
    (
        "rendering.py",
        "input",
        "self.print(_keep_choices_whole(prompt, self), end='', "
        "soft_wrap=False)",
    ): "a question `Prompt` built from a `literal`, folded between words",
    (
        "rendering.py",
        "input",
        "super().input(prompt, **options)",
    ): "the answer is read once the question is written",
    (
        "rendering.py",
        "prompt_line",
        "Prompt.ask(literal(label, 'prompt'), console=err_console, "
        "default=default)",
    ): "Rich wraps a prompt default in a `Text`, never read as markup",
}


def _constant(node: ast.expr) -> bool:
    if isinstance(node, ast.Tuple):
        return all(_constant(item) for item in node.elts)
    return isinstance(node, ast.Constant)


def _literal_on_console(node: ast.expr, safe: set[str]) -> bool:
    """Whether Rich shows this value as text, never as markup."""

    def check(item: ast.expr) -> bool:
        return _literal_on_console(item, safe)

    match node:
        case ast.Constant(value=str()):
            return True
        case ast.Name(id=name):
            return name in safe
        case ast.List(elts=items):
            return all(check(item) for item in items)
        case ast.ListComp(elt=item) | ast.GeneratorExp(elt=item):
            return check(item)
        case ast.Starred(value=item):
            return check(item)
        case ast.IfExp(body=body, orelse=orelse):
            return check(body) and check(orelse)
        case ast.Call(func=ast.Name(id="literal"), keywords=[]):
            return True
        case ast.Call(func=ast.Name(id="Text"), args=[ast.Constant()]):
            return not node.keywords
        case ast.Call(func=ast.Name(id=name)) if name in _BUILDERS:
            return True
        # Their arguments are checked as writes of their own.
        case ast.Call(func=ast.Name(id="Table" | "Group")):
            return True
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id="Text"), attr="assemble")
        ):
            return not node.keywords and all(
                _constant(item) or check(item) for item in node.args
            )
        case ast.Call(
            func=ast.Attribute(
                value=ast.Call(func=ast.Name(id="Text"), args=[ast.Constant()]),
                attr="join",
            ),
            args=[item],
        ):
            return check(item)
        case _:
            return False


def _plain_on_terminal(node: ast.expr) -> bool:
    """Whether a `typer.echo` argument carries no raw control character."""
    match node:
        case ast.Constant(value=str()):
            return True
        case ast.Call(
            func=ast.Name(id="make_control_characters_visible"), args=[_]
        ):
            return not node.keywords
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id="json"), attr="dumps"),
            args=[_],
        ):
            return all(k.arg in {"indent", "sort_keys"} for k in node.keywords)
        case _:
            return False


def _keywords_constant(call: ast.Call, *named: str) -> bool:
    """Whether every keyword is a constant, or one the caller checks."""
    return all(
        k.arg in named or (k.arg is not None and _constant(k.value))
        for k in call.keywords
    )


def _on_console(call: ast.Call, *consoles: str) -> bool:
    return any(
        k.arg == "console" and ast.unparse(k.value) in consoles
        for k in call.keywords
    )


def _admitted_write(call: ast.Call, safe: set[str]) -> bool:
    """A write of one text: print, echo, spinner, question, progress."""
    args = call.args
    names = {keyword.arg for keyword in call.keywords}
    literal = all(_literal_on_console(item, safe) for item in args)

    match ast.unparse(call.func):
        case "console.print" | "err_console.print":
            return literal and not names
        case "err_console.status":
            return (
                len(args) == 1
                and literal
                and names <= {"spinner"}
                and _keywords_constant(call)
            )
        case "typer.echo":
            return (
                len(args) == 1
                and _plain_on_terminal(args[0])
                and names <= {"nl", "err"}
                and _keywords_constant(call)
            )
        case "Confirm.ask" | "Prompt.ask":
            return (
                len(args) == 1
                and literal
                and _on_console(call, "err_console")
                and _keywords_constant(call, "console")
            )
        # No column of an admitted `Progress` reads its description as
        # markup, so only control characters matter here.
        case "progress.add_task":
            return (
                len(args) == 1
                and _plain_on_terminal(args[0])
                and names <= {"total"}
            )
        case "progress.update":
            return len(args) == 1 and names <= {"completed", "total"}
        case "live.update":
            return len(args) == 1 and literal and not names
        case _:
            return _admitted_widget(call, safe)


def _admitted_widget(call: ast.Call, safe: set[str]) -> bool:
    """A table, a group or a live display, built from literal parts."""
    args = call.args
    name = (
        call.func.attr
        if isinstance(call.func, ast.Attribute)
        else ast.unparse(call.func)
    )
    match name:
        case "add_row" | "add_column" | "Table" | "Group":
            return all(
                _literal_on_console(item, safe) for item in args
            ) and all(
                k.arg is not None
                and (_constant(k.value) or _literal_on_console(k.value, safe))
                for k in call.keywords
            )
        case "TextColumn":
            markup_off = any(
                k.arg == "markup" and ast.unparse(k.value) == "False"
                for k in call.keywords
            )
            return (
                len(args) == 1
                and _constant(args[0])
                and markup_off
                and _keywords_constant(call)
            )
        # Without columns, Rich adds its own, which read markup.
        case "Progress":
            return (
                bool(args)
                and all(
                    isinstance(item, ast.Call)
                    and ast.unparse(item.func) in _COLUMNS
                    for item in args
                )
                and _on_console(call, "err_console")
                and _keywords_constant(call, "console")
            )
        # A column can print a text of its own: constants only.
        case (
            "SpinnerColumn"
            | "BarColumn"
            | "MofNCompleteColumn"
            | "TimeElapsedColumn"
        ):
            return all(map(_constant, args)) and _keywords_constant(call)
        case "Live":
            return (
                not args
                and _on_console(call, "console", "err_console")
                and _keywords_constant(call, "console")
            )
        case _:
            return False


def _scope_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            break
    return node


def _binding_is_literal(
    node: ast.Name, parents: dict[ast.AST, ast.AST], safe: set[str]
) -> bool:
    parent = parents[node]
    match parent:
        case ast.Assign(targets=[_], value=value):
            return _literal_on_console(value, safe)
        case ast.AnnAssign(value=value) if value is not None:
            return _literal_on_console(value, safe)
        case ast.For(target=target, iter=iterable) if target is node:
            return _literal_on_console(iterable, safe)
        case ast.Tuple(elts=[_, item]) if item is node:
            match parents[parent]:
                case ast.For(
                    iter=ast.Call(func=ast.Name(id="enumerate"), args=[source])
                ):
                    return _literal_on_console(source, safe)
    return False


def _use_is_literal(
    node: ast.Name, parents: dict[ast.AST, ast.AST], safe: set[str]
) -> bool:
    """Whether this read cannot slip raw text into the value."""
    parent = parents[node]
    match parent:
        case ast.Return() | ast.For() | ast.Starred():
            return True
        case ast.Call(func=ast.Attribute(attr=method)):
            return method in _WRITER_METHODS | {"append"}
        case ast.Call(func=ast.Name(id=function)) if parent.func is not node:
            return function in _WRITER_NAMES | {
                "enumerate",
                "_keep_hashes_whole",
            }
        case ast.Attribute(attr="add_row" | "add_column"):
            return True
        case ast.Attribute(attr="append"):
            match parents[parent]:
                case ast.Call(args=[item]):
                    return _literal_on_console(item, safe)
    return False


def _safe_names(scope: ast.AST, parents: dict[ast.AST, ast.AST]) -> set[str]:
    """Names of a function whose every binding and use keeps them literal."""
    parameters = {n.arg for n in ast.walk(scope) if isinstance(n, ast.arg)}
    # Nested functions included: a closure can fill an outer list.
    uses: dict[str, list[ast.Name]] = {}
    for node in ast.walk(scope):
        if isinstance(node, ast.Name):
            uses.setdefault(node.id, []).append(node)

    def keeps_literal(node: ast.Name, safe: set[str]) -> bool:
        if isinstance(node.ctx, ast.Store):
            return _binding_is_literal(node, parents, safe)
        return _use_is_literal(node, parents, safe | {node.id})

    safe: set[str] = set()
    while True:
        found = {
            name
            for name, occurrences in uses.items()
            if name not in parameters
            and name not in safe
            and any(isinstance(n.ctx, ast.Store) for n in occurrences)
            and all(keeps_literal(n, safe) for n in occurrences)
        }
        if not found:
            return safe
        safe |= found


def _exit_code(node: ast.expr) -> bool:
    """Whether this value is an exit code by its form, so never a text."""
    match node:
        case ast.Constant(value=int()) | ast.Name(id="exit_code"):
            return True
        case ast.Attribute(value=ast.Name(id=name)):
            return name.endswith("ExitCode")
        case ast.Call(func=ast.Name(id=name)):
            return name.endswith("_exit_code")
        case _:
            return False


def _admitted_ending(call: ast.Call) -> bool:
    """An error or exit carries a code, or a text made visible."""
    args = call.args
    match ast.unparse(call.func):
        case "typer.BadParameter":
            return (
                len(args) == 1
                and _plain_on_terminal(args[0])
                and _keywords_constant(call)
            )
        case "typer.Exit":
            return not args and all(
                k.arg == "code" and _exit_code(k.value) for k in call.keywords
            )
        case _:
            return (
                not call.keywords
                and len(args) <= 1
                and all(_exit_code(a) or _plain_on_terminal(a) for a in args)
            )


def _import_refused(node: ast.Import | ast.ImportFrom) -> bool:
    """Whether an import could hand `cli/` a writer under an unknown name."""
    match node:
        case ast.Import(names=aliases):
            return any(
                alias.name.split(".")[0] in _CLOSED_MODULES
                and (alias.asname or alias.name not in _WHOLE_IMPORTS)
                for alias in aliases
            )
        case ast.ImportFrom(level=0, module=str(module), names=aliases):
            root = module.split(".")[0]
            if root == "rich" or module in _TYPER_IMPORTS:
                offered = (_RICH_IMPORTS | _TYPER_IMPORTS).get(module, set())
                return any(a.asname or a.name not in offered for a in aliases)
            return root in _CLOSED_MODULES or any(
                a.name in _LIBRARY_NAMES | _CONSOLES | {"*"}
                or a.asname in _TRUSTED_NAMES
                for a in aliases
            )
        case _:  # A relative import.
            return True


def _way_out_refused(node: ast.AST, parent: ast.AST | None) -> bool:
    """A library writer, or a message that ends the command."""
    called = isinstance(parent, ast.Call) and parent.func is node
    match node:
        case ast.Import() | ast.ImportFrom():
            return _import_refused(node)
        case ast.Name(id="exit" | "quit" | "__import__"):
            return True
        case ast.Attribute(
            value=ast.Name(id="typer" | "click" as library), attr=attr
        ) if (attr not in _LIBRARY_ATTRIBUTES[library]):
            return True
        # `rendering.Progress`, `error_boundary.typer`.
        case ast.Attribute(attr=attr) if attr in _LIBRARY_NAMES:
            return True
        case ast.Name() | ast.Attribute() if ast.unparse(node) in _ENDINGS:
            # Caught, raised bare or looked into, it carries no text.
            silent = ast.ExceptHandler | ast.Tuple | ast.Raise | ast.Attribute
            return not (called or isinstance(parent, silent))
        # `ctx.fail("...")` and `ctx.exit("...")` write their text too.
        case ast.Attribute(attr="fail" | "exit", value=value):
            return ast.unparse(value) != "error_boundary"
        case _:
            return False


def _reference_refused(
    node: ast.AST, parents: dict[ast.AST, ast.AST], file: str
) -> bool:
    """A writer reached by another route: alias, import, shadowed helper."""
    parent = parents.get(node)
    if _way_out_refused(node, parent):
        return True
    called = isinstance(parent, ast.Call) and parent.func is node
    attribute_of = (
        parent.attr
        if isinstance(parent, ast.Attribute) and parent.value is node
        else None
    )
    match node:
        case ast.Name(id=name, ctx=ast.Load()) if name in {"print", "input"}:
            return not called
        case ast.Name(id=name, ctx=ast.Load()) if name in _RECEIVER_ONLY:
            return attribute_of is None
        case ast.Name(id=name, ctx=ast.Store()) | ast.arg(arg=name) if (
            name in _TRUSTED_NAMES
        ):
            return True
        case ast.FunctionDef(name=name) if name in _TRUSTED_NAMES:
            return file != "rendering.py"
    match node:
        case ast.Name(id=name, ctx=ast.Load()) | ast.Attribute(
            attr=name, ctx=ast.Load()
        ) if (name in _CONSOLES):
            if isinstance(parent, ast.keyword):
                return parent.arg != "console"
            if attribute_of in {"print", "status"}:
                outer = parents.get(parents[node])
                return not (
                    isinstance(outer, ast.Call) and outer.func is parent
                )
            return attribute_of not in {"width", "is_terminal"}
    if isinstance(node, ast.Attribute):
        if node.attr in {"stdout", "stderr", "__stdout__", "__stderr__"}:
            if ast.unparse(node.value) == "sys":
                return attribute_of not in {"flush", "isatty"}
        return node.attr in _WRITE_ONLY_ATTRIBUTES and not called
    return False


def _refused_writes(
    source: str,
    file: str,
    exact: dict[tuple[str, str, str], str] = _EXACT_WRITES,
) -> list[tuple[str, str]]:
    """(function, code) for every terminal write the guard does not admit."""
    tree = ast.parse(source)
    parents = {
        child: node
        for node in ast.walk(tree)
        for child in ast.iter_child_nodes(node)
    }
    safe_by_scope: dict[ast.AST, set[str]] = {}
    refused = []
    for node in ast.walk(tree):
        scope = _scope_of(node, parents)
        function = getattr(scope, "name", "<module>")
        if scope not in safe_by_scope:
            safe_by_scope[scope] = _safe_names(scope, parents)
        safe = safe_by_scope[scope]
        if _reference_refused(node, parents, file):
            # An import says enough alone; its parent can be the module.
            shown = (
                node
                if isinstance(node, ast.Import | ast.ImportFrom)
                else parents.get(node, node)
            )
            refused.append((function, ast.unparse(shown)))
        match node:
            # Rich's highlighter paints what qbit-ops did not choose to.
            case ast.keyword(arg="highlight" | "highlighter", value=value) if (
                ast.unparse(value) != "False"
            ):
                refused.append((function, ast.unparse(parents[node])))
            case ast.Return(value=value) if (
                function in _BUILDERS and value is not None
            ):
                if not _literal_on_console(value, safe):
                    refused.append((function, ast.unparse(node)))
            case ast.Call(func=func) if ast.unparse(func) in _ENDINGS:
                if not _admitted_ending(node):
                    refused.append((function, ast.unparse(node)))
            case ast.Call(func=func):
                if not (
                    (
                        isinstance(func, ast.Attribute)
                        and (
                            func.attr in _WRITER_METHODS | {"from_markup"}
                            or (
                                func.attr in {"confirm", "prompt"}
                                and ast.unparse(func.value)
                                in {"typer", "click"}
                            )
                        )
                    )
                    or (
                        isinstance(func, ast.Name)
                        and func.id in _WRITER_NAMES | _COLUMNS
                    )
                ):
                    continue
                code = ast.unparse(node)
                if (file, function, code) in exact:
                    continue
                if not _admitted_write(node, safe):
                    refused.append((function, code))
    return refused


def test_every_terminal_write_in_cli_takes_an_admitted_form() -> None:
    files = production_python_files(CLI_DIR)
    assert CLI_DIR / "rendering.py" in files

    offenders = {
        str(path.relative_to(CLI_DIR)): refused
        for path in files
        if (
            refused := _refused_writes(
                path.read_text(encoding="utf-8"), path.name
            )
        )
    }

    assert not offenders, (
        "Write third-party text through `rendering.literal` or "
        "`rendering.print_line`, ask through `rendering.confirm` or "
        "`prompt_line`, wait through `rendering.transient_spinner`. A name "
        "of rich or typer that `cli/` does not take yet goes in "
        "_RICH_IMPORTS or _LIBRARY_ATTRIBUTES, with the guard case that "
        f"reads its writes. Refused: {offenders}"
    )


def test_every_exact_write_exists_and_needs_its_entry() -> None:
    """An entry whose call is gone, or now passes by itself, is removed."""
    refused = {
        (path.name, function, code)
        for path in production_python_files(CLI_DIR)
        for function, code in _refused_writes(
            path.read_text(encoding="utf-8"), path.name, exact={}
        )
    }

    assert not set(_EXACT_WRITES) - refused


def _in_function(body: str) -> str:
    return "def command(value, values):\n" + textwrap.indent(body, "    ")


@pytest.mark.parametrize(
    "body",
    [
        "print(value)",
        "input('Name: ')",
        "typer.echo(value)",
        "typer.echo(f'Name: {value}')",
        "typer.echo(message=value)",
        "typer.echo(make_control_characters_visible(value, keep_layout=True))",
        "typer.echo(json.dumps(value, ensure_ascii=False))",
        "typer.secho('Done')",
        "typer.confirm('Sure?')",
        "typer.prompt('Name')",
        "click.echo('Done')",
        "sys.stdout.write('Done')",
        "os.write(1, value)",
        "console.print(value)",
        "console.print(f'{value}')",
        "console.print('Name', value)",
        "console.print(literal(value), markup=True)",
        "console.print(Text(value))",
        "console.print(Text.assemble((value, 'bold')))",
        "console.print(literal(value, keep_layout=True))",
        "console.print(Panel(value))",
        "console.print(Text.from_markup(value))",
        "console.input('Name: ')",
        "console.log('Done')",
        "rendering.console.print('Done')",
        "Console().print('Done')",
        "err_console.status(value)",
        "err_console.status(f'Reaching {value}...')",
        "Confirm.ask(value, console=err_console)",
        "Confirm.ask(literal(value))",
        "Prompt.ask(value, console=err_console)",
        "table.add_row(value)",
        "table.add_row(*values)",
        "table.add_column(value)",
        "table = Table(title=value)",
        "TextColumn(value, markup=False)",
        "TextColumn('{task.description}')",
        "progress.add_task(value)",
        "progress.update(value, description=value)",
        "live.update(value)",
        "parts = [literal(value)]\nparts.append(value)\n"
        "console.print(Group(*parts))",
        "parts = []\nparts.extend(values)\nconsole.print(Group(*parts))",
        "parts = []\nparts[0] = value\nconsole.print(Group(*parts))",
        "parts = []\nalias = parts\nconsole.print(Group(*parts))",
        "parts = []\nparts += values\nconsole.print(Group(*parts))",
        "table = Table()\ntable.title = value\nconsole.print(table)",
        "parts = []\ndef add():\n    parts.append(value)\n"
        "console.print(Group(*parts))",
        "echo = typer.echo",
        "say = print",
        "out = sys.stdout",
        "screen = console",
        "show = console.print",
        "library = typer",
        "getattr(console, 'print')(value)",
        "literal = str\nconsole.print(literal(value))",
        "from typer import echo",
        "from qbit_ops.cli.rendering import console",
        "from html import escape as literal",
        "import logging",
        "import typer as library",
        # A progress display whose columns read the description as markup.
        "with Progress(console=err_console, transient=True) as progress:\n"
        "    progress.add_task(make_control_characters_visible(value))",
        "Progress(console=err_console)",
        "Progress(*values, console=err_console)",
        "Progress(TextColumn('{task.description}'), console=err_console)",
        "Progress(SpinnerColumn(finished_text=value), console=err_console)",
        "column = SpinnerColumn(finished_text=value)",
        "MofNCompleteColumn(separator=value)",
        "progress.add_task(f'{value}')",
        "progress.update(value, description=json.dumps(value))",
        "progress.track(values, description=value)",
        # The highlighter turned back on.
        "table = Table(highlight=True)",
        "screen_of_its_own = _SafeConsole(highlight=True)",
        "column = TextColumn('{task.description}', markup=False, "
        "highlighter=None)",
        "console.highlighter = value",
        "mark = console.highlighter(value)",
        # Writers the guard does not know by name.
        "from rich.status import Status\n"
        "Status(f'Testing {value}...', console=err_console)",
        "from rich.progress import track\n"
        "track(values, description=value, console=err_console)",
        "typer.progressbar(values, label=value)",
        "typer.echo_via_pager(value)",
        "typer.launch(value)",
        "click.progressbar(values, label=value)",
        "click.echo_via_pager(value)",
        "from rich.pretty import pprint",
        "from rich import print",
        "from rich import print as show",
        "from rich import console",
        "from rich.console import *",
        "from rich.text import Text as Line",
        "from typer import progressbar",
        "from click import echo_via_pager",
        "from click import *",
        "import rich",
        "import rich.progress",
        "import click",
        "import builtins",
        "import importlib",
        "from importlib import import_module",
        "__import__('rich').print(value)",
        "from . import rendering",
        "from ..rendering import print_line",
        "from logging import warning",
        "from warnings import warn",
        "from getpass import getpass",
        # A library reached through another module of qbit-ops.
        "from qbit_ops.cli.rendering import Progress",
        "from qbit_ops.cli.rendering import *",
        "from qbit_ops.cli.error_boundary import typer",
        "rendering.Progress(console=err_console)",
        "rendering.Table(title=value)",
        "error_boundary.typer.progressbar(values)",
        # Text carried by a raised error or an exit, written as it is.
        "raise typer.BadParameter(f'Bad value {value}')",
        "raise typer.BadParameter(value)",
        "raise typer.BadParameter(message=value)",
        "raise typer.BadParameter('Bad value', param_hint=value)",
        "raise typer.Exit(f'{value}')",
        "raise typer.Exit(code=value)",
        "raise typer.Exit(code=f'{value}')",
        "sys.exit(f'{value}')",
        "sys.exit(value)",
        "raise SystemExit(f'{value}')",
        "raise SystemExit(value)",
        "stop = sys.exit",
        "stop = typer.Exit",
        "exit(value)",
        "quit(value)",
        "from typer.core import rich_utils",
        "from typer.core import TyperGroup as Group",
        "rendering.TyperGroup",
        "ctx.fail(value)",
        "ctx.exit(value)",
        "sys.stderr.write(value)",
    ],
)
def test_the_write_guard_refuses(body: str) -> None:
    assert _refused_writes(_in_function(body), "command.py")


@pytest.mark.parametrize(
    "body",
    [
        "console.print()",
        "console.print('[bold]Done[/bold]')",
        "console.print(literal(value))",
        "console.print(Text.assemble(('!', 'bold'), ' ', literal(value)))",
        "err_console.status(literal(value), spinner='dots')",
        "Confirm.ask(literal(value, 'prompt'), console=err_console, "
        "default=False)",
        "Prompt.ask(literal(value), console=err_console, password=True)",
        "typer.echo('No trackers found.')",
        "typer.echo(make_control_characters_visible(value))",
        "typer.echo(json.dumps(value, indent=2, sort_keys=True))",
        "table = Table(title=literal(value))\ntable.add_column('Code')\n"
        "table.add_row(literal(value), "
        "Text('\\n').join(literal(line) for line in values))\n"
        "console.print(table)",
        "parts = [literal(value)]\nparts.append('')\n"
        "console.print(Group(*parts))",
        "rows = [[literal(cell) for cell in row] for row in values]\n"
        "for line in rows:\n    table.add_row(*line)",
        "progress.add_task(make_control_characters_visible(value), "
        "total=value)",
        "progress.update(value, completed=value, total=value)",
        "live.update(build_status_renderable(value))",
        "TextColumn('{task.description}', markup=False)",
        "Progress(SpinnerColumn(), console=err_console, transient=True)",
        "Live(console=console, auto_refresh=False)",
        "rendering.print_line(value)",
        "sys.stdout.flush()",
        "Progress(SpinnerColumn(), TextColumn('{task.description}', "
        "markup=False), console=err_console)",
        "import sys",
        "import typer",
        "from rich.progress import BarColumn, Progress",
        "from rich.text import Text",
        "from typer.core import TyperCommand, TyperGroup",
        "from qbit_ops.cli import error_boundary, rendering",
        "error_boundary.fail(value)",
        "raise typer.BadParameter('Use --hash or --all.', param_hint='--hash')",
        "raise typer.BadParameter(make_control_characters_visible(value))",
        "raise typer.Exit()",
        "raise typer.Exit(code=1)",
        "raise typer.Exit(code=ExitCode.SUCCESS)",
        "raise typer.Exit(code=status_exit_code(value))",
        "raise typer.Exit(code=exit_code)",
        "sys.exit()",
        "sys.exit(2)",
        "sys.exit(make_control_characters_visible(value))",
        "raise SystemExit(ExitCode.ERROR)",
        "try:\n    pass\nexcept typer.Exit:\n    raise",
        "try:\n    pass\nexcept (typer.Exit, KeyboardInterrupt):\n    raise",
    ],
)
def test_the_write_guard_admits(body: str) -> None:
    assert _refused_writes(_in_function(body), "command.py") == []


@pytest.mark.parametrize(("file", "function", "call"), sorted(_EXACT_WRITES))
def test_an_exact_write_is_admitted_only_where_listed(
    file: str, function: str, call: str
) -> None:
    source = f"def {function}():\n    {call}\n"
    elsewhere = f"def other():\n    {call}\n"

    assert _refused_writes(source, file) == []
    assert _refused_writes(elsewhere, file)

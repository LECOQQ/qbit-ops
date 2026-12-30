"""Enforce the TUI's security/layering boundary statically.

Mirrors `tests/test_errors.py`'s AST-based approach: a compile-time
guarantee, not just a runtime test, that TUI modules never import a
raw-secret-producing helper, an out-of-scope mutation function, or the
CLI module. A riskier change goes through `tui/state.py` alone, behind its
preview and its confirmation.

Every gate below inspects *imported names*, never a call-site value --
see `test_import_scan_cannot_see_a_delete_value_reaching_build_bulk_plan`
for the resulting blind spot.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import get_args
from unittest.mock import MagicMock

import pytest

import qbit_core.qbit.protocols
import qbit_ops.tui
import qbit_ops.tui.state
from qbit_core.features.torrents import read_torrent_items
from qbit_core.shared.execution import (
    MUTATION_RISK,
    MutationOperation,
    MutationRisk,
)
from qbit_ops.tui.state import TuiBulkAction
from tests.support import production_python_files

TUI_PACKAGE_DIR = Path(qbit_ops.tui.__file__).parent

_ALLOWED_TORRENTS_MUTATION_NAMES = {
    "apply_bulk_torrent_action",
    "build_bulk_action_plan_from_snapshot",
}
_FORBIDDEN_TORRENTS_NAMES = {
    "list_torrents_with_trackers",
    "_get_tracker_details",
    "plan_bulk_torrent_action",
}
_FORBIDDEN_TRACKERS_NAMES = {
    "plan_tracker_addition",
    "apply_tracker_addition",
    "plan_tracker_removal",
    "apply_tracker_removal",
    "plan_tracker_replacement",
    "apply_tracker_replacement",
    "plan_tracker_passkey_replacement",
    "apply_tracker_passkey_replacement",
}
#: The tracker changes the TUI writes, named one by one, and imported by
#: `tui/state.py` alone: each is riskier than LOW.
_TRACKER_CHANGE_NAMES = {
    "plan_tracker_addition",
    "apply_tracker_addition",
    "plan_tracker_removal",
    "apply_tracker_removal",
    "plan_tracker_replacement",
    "apply_tracker_replacement",
    "apply_tracker_passkey_replacement",
}
#: What the TUI takes from the backup module, in `tui/state.py` alone.
_BACKUP_NAMES = {
    "BackupExportError",
    "BackupRestorePlan",
    "BackupRestoreResult",
    "apply_backup_restore",
    "count_rss_rules",
    "export_destination_problem",
    "export_instance_state",
    "load_export_file",
    "plan_backup_restore",
    "write_export_file",
}
#: Among them, what writes: a file, then a server.
_BACKUP_WRITE_NAMES = {"write_export_file", "apply_backup_restore"}
#: What writes the transfer settings of a server.
_TRANSFER_WRITE_NAMES = {
    "set_alternative_mode",
    "set_alternative_limits",
    "set_global_limits",
    "restore_transfer_settings",
}


def _tui_module_files() -> list[Path]:
    """List every TUI module recursively, including future subdirectories.

    Recursion matters: a future subdirectory split must not leave files
    unscanned and silently make this security boundary vacuous.
    """
    files = production_python_files(TUI_PACKAGE_DIR)
    assert files, f"expected at least one .py file under {TUI_PACKAGE_DIR}"
    return files


def _imported_names_by_module(source: str) -> dict[str, set[str]]:
    tree = ast.parse(source)
    imports: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.setdefault(alias.name, set())
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.setdefault(node.module, set()).update(
                alias.name for alias in node.names
            )
    return imports


def test_tui_modules_never_import_the_cli_package() -> None:
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        leaked = {
            module
            for module in imports
            if module == "qbit_ops.cli" or module.startswith("qbit_ops.cli.")
        }
        assert not leaked, (
            f"{path} must never import the CLI package ({leaked}) -- a TUI "
            "must not depend on the CLI layer."
        )


def test_tui_never_imports_raw_tracker_helpers_or_unbounded_planner() -> None:
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        torrents_names = imports.get("qbit_core.features.torrents", set())
        leaked = torrents_names & _FORBIDDEN_TORRENTS_NAMES
        assert not leaked, (
            f"{path} imports forbidden qbit_core.features.torrents names: "
            f"{leaked} -- raw tracker details and the "
            "always-rescanning/`--all` planner must never reach the TUI."
        )


def test_tui_may_only_import_the_two_low_risk_bulk_mutation_functions() -> None:
    """Positive companion to the negative test above: also proves the
    surface is not empty, not just not-too-large."""
    found: set[str] = set()
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        found |= imports.get("qbit_core.features.torrents", set()) & (
            _ALLOWED_TORRENTS_MUTATION_NAMES | _FORBIDDEN_TORRENTS_NAMES
        )
    assert found <= _ALLOWED_TORRENTS_MUTATION_NAMES
    assert "apply_bulk_torrent_action" in found
    assert "build_bulk_action_plan_from_snapshot" in found


def test_tui_modules_never_import_tracker_mutation_functions() -> None:
    state = Path(qbit_ops.tui.state.__file__)
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        trackers_names = imports.get("qbit_core.features.trackers", set())
        leaked = trackers_names & _FORBIDDEN_TRACKERS_NAMES
        if path == state:
            leaked -= _TRACKER_CHANGE_NAMES
        assert not leaked, (
            f"{path} imports forbidden qbit_core.features.trackers "
            f"mutation names: {leaked} -- only tui/state.py writes a "
            "tracker change."
        )


def test_a_riskier_change_passes_by_its_reread_preview_and_confirmation() -> (
    None
):
    """A tracker change is written by `apply_tracker_plan`, which reads
    again against the preview shown, and asked only by the confirmation of
    the window that shows it."""
    appliers = {
        name for name in _TRACKER_CHANGE_NAMES if name.startswith("apply_")
    }
    source = Path(qbit_ops.tui.state.__file__).read_text(encoding="utf-8")
    naming = {
        function.name
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and node.id in appliers
    }
    assert naming == {"_tracker_apply"}

    ((applying, _),) = _tui_calls_to("_tracker_apply")
    assert applying.name == "apply_tracker_plan"
    assert "says_the_same" in {
        node.attr
        for node in ast.walk(applying)
        if isinstance(node, ast.Attribute)
    }
    # One instance is sent from `_tracker_sender`, each of several from the
    # `send` it returns, and only a confirmation runs `_tracker_sender`.
    asked = [f.name for f, _ in _tui_calls_to("apply_tracker_plan")]
    assert sorted(asked) == ["_tracker_sender", "_tracker_sender", "send"]
    assert [f.name for f, _ in _tui_calls_to("_tracker_sender")] == ["confirm"]


def test_a_delete_passes_by_its_reread_preview_and_confirmation() -> None:
    """A delete is planned by `_delete_plan` and recorded by
    `apply_delete_plan`, which reads again against the preview shown, and
    only a window's `confirm` asks for it."""
    planned = [
        function.name
        for function, call in _tui_calls_to(
            "build_bulk_action_plan_from_snapshot"
        )
        if any(
            isinstance(argument, ast.Constant) and argument.value == "delete"
            for argument in call.args
        )
    ]
    assert planned == ["_delete_plan"]
    asked = {function.name for function, _ in _tui_calls_to("_delete_plan")}
    assert asked == {"collect_delete_plans"}

    source = Path(qbit_ops.tui.state.__file__).read_text(encoding="utf-8")
    recording = [
        function
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.FunctionDef)
        and any(
            isinstance(node, ast.Attribute) and node.attr == "TORRENTS_DELETE"
            for node in ast.walk(function)
        )
    ]
    assert [function.name for function in recording] == ["apply_delete_plan"]
    assert "says_the_same" in {
        node.attr
        for node in ast.walk(recording[0])
        if isinstance(node, ast.Attribute)
    }

    # One instance is sent from `_sender`, each of several from
    # `_send_share`, which only `_sender` runs.
    sending = [f.name for f, _ in _tui_calls_to("apply_delete_plan")]
    assert sorted(sending) == ["_send_share", "_sender"]
    # The call of `_send_share` is in the function `_sender` returns.
    several = [f.name for f, _ in _tui_calls_to("_send_share")]
    assert sorted(several) == ["_sender", "send"]
    assert [f.name for f, _ in _tui_calls_to("_sender")] == ["confirm"]


def test_a_restore_passes_by_its_reread_preview_and_confirmation() -> None:
    state = Path(qbit_ops.tui.state.__file__).read_text(encoding="utf-8")
    naming = {
        function.name
        for function in ast.walk(ast.parse(state))
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and node.id == "apply_backup_restore"
    }
    # `restore` is the closure `apply_restore` hands to the journal.
    assert naming == {"apply_restore", "restore"}

    # Handed to the worker, not called: every mention is looked at.
    asked = [
        function.name
        for path in _tui_module_files()
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute) and node.attr == "apply_restore"
    ]
    assert asked == ["confirm"]


def test_the_tui_switches_the_alternative_mode_from_its_state_only() -> None:
    state = Path(qbit_ops.tui.state.__file__)
    found: set[str] = set()
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        names = imports.get("qbit_core.features.transfer", set())
        leaked = names & _TRANSFER_WRITE_NAMES
        if path == state:
            found |= leaked
            leaked = leaked - {"set_alternative_mode"}
        assert not leaked, (
            f"{path} imports transfer writes: {leaked} -- only tui/state.py "
            "switches the alternative mode, and writes no limit."
        )
    assert "set_alternative_mode" in found


def _client_writes() -> set[str]:
    """Every method of a client that writes, as the protocols name them."""
    named: dict[bool, set[str]] = {True: set(), False: set()}
    for name, protocol in vars(qbit_core.qbit.protocols).items():
        if name.endswith(("Mutator", "Reader")):
            named[name.endswith("Mutator")].update(
                method
                for method in vars(protocol)
                if not method.startswith("_")
            )
    return named[True] - named[False]


def _is_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def _ways_around(source: str) -> set[str]:
    """What reaches a write without importing it by its name, which the
    scans above could not see.
    """
    writes = _client_writes()
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(
                alias.name
                for alias in node.names
                if alias.name.split(".")[0] == "qbit_core"
            )
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                whole = f"{node.module}.{alias.name}"
                if node.module.split(".")[0] == "qbit_core" and (
                    alias.name == "*" or _is_module(whole)
                ):
                    found.add(whole)
                if (
                    alias.name in _FORBIDDEN_TRACKERS_NAMES
                    and node.module != "qbit_core.features.trackers"
                ) or (
                    alias.name in _TRANSFER_WRITE_NAMES
                    and node.module != "qbit_core.features.transfer"
                ):
                    found.add(whole)
                if (
                    alias.name in _BACKUP_WRITE_NAMES
                    and node.module != "qbit_core.features.backup"
                ):
                    found.add(whole)
        elif isinstance(node, ast.Attribute):
            if node.attr in (
                writes
                | _FORBIDDEN_TRACKERS_NAMES
                | _TRANSFER_WRITE_NAMES
                | _BACKUP_WRITE_NAMES
            ):
                found.add(node.attr)
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, str) and node.value in writes:
                found.add(node.value)
        elif isinstance(node, ast.Name):
            if node.id in {"import_module", "__import__"}:
                found.add(node.id)
    return found


def test_the_tui_reaches_no_write_around_its_imported_names() -> None:
    for path in _tui_module_files():
        found = _ways_around(path.read_text(encoding="utf-8"))
        assert not found, f"{path} reaches a write by {found}"


@pytest.mark.parametrize(
    "source",
    [
        "import qbit_core.features.trackers",
        "import qbit_core.features.trackers as changes",
        "from qbit_core.features import trackers",
        "from qbit_core.features import trackers as changes",
        "from qbit_core import features",
        "from qbit_core.features.trackers import *",
        "client.torrents_remove_trackers(torrent_hash, urls)",
        "write = self.client.torrents_edit_tracker",
        "getattr(client, 'torrents_add_trackers')(torrent_hash, url)",
        "client.torrents_delete(delete_files=True, torrent_hashes=found)",
        "state.apply_tracker_removal(client, plan)",
        "from qbit_ops.tui.state import apply_tracker_removal",
        "import_module('qbit_core.features.trackers')",
        "from qbit_core.features import transfer",
        "from qbit_ops.tui.state import set_alternative_mode",
        "state.set_global_limits(client, limits)",
        "client.transfer_set_speed_limits_mode(intended_state=True)",
        "from qbit_ops.tui.state import write_export_file",
        "state.apply_backup_restore(client, plan)",
    ],
)
def test_a_way_around_the_imported_names_is_seen(source: str) -> None:
    assert _ways_around(source)


def test_the_tui_reaches_a_backup_from_its_state_only() -> None:
    """A backup holds raw tracker keys: only the state reads or writes it."""
    state = Path(qbit_ops.tui.state.__file__)
    found: set[str] = set()
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        names = imports.get("qbit_core.features.backup", set())
        if path == state:
            found = names
            names = names - _BACKUP_NAMES
        assert not names, f"{path} imports from the backup module: {names}"
    assert "write_export_file" in found


def test_tui_modules_never_import_ui_module() -> None:
    """Subsumed by, but kept alongside, the broader
    `test_tui_modules_never_import_the_cli_package` check above, for an
    explicit positive pin on this specific module."""
    for path in _tui_module_files():
        imports = _imported_names_by_module(path.read_text(encoding="utf-8"))
        assert "qbit_ops.cli.rendering" not in imports, (
            f"{path} must never import qbit_ops.cli.rendering -- see "
            "what both surfaces show lives in qbit_core."
        )


def test_tui_imports_no_mutation_surface_beyond_the_allowed_names() -> None:
    """The gates above intersect imports with a *fixed* forbidden list, so
    a mutation function that does not exist yet would be invisible to
    them. This checks the *shape* of every imported name instead --
    anything that looks like a planner or an applier must be one of the
    sanctioned functions: the bulk pair, the pair that adds a torrent,
    the pair that undoes a change, and in `tui/state.py` alone the tracker
    changes. `inspected` is asserted non-zero so a module filter that
    stops matching anything cannot pass this vacuously."""
    allowed = {
        "qbit_core.features.torrents.apply_bulk_torrent_action",
        "qbit_core.features.torrents.build_bulk_action_plan_from_snapshot",
        "qbit_core.features.torrent_import.apply_torrent_add",
        "qbit_core.features.torrent_import.plan_torrent_add",
        "qbit_core.features.undo.apply_undo",
        "qbit_core.features.undo.plan_undo",
    }
    state = Path(qbit_ops.tui.__file__).parent / "state.py"
    allowed_in_state = {
        "qbit_core.features.trackers.plan_tracker_addition",
        "qbit_core.features.trackers.apply_tracker_addition",
        "qbit_core.features.trackers.plan_tracker_removal",
        "qbit_core.features.trackers.apply_tracker_removal",
        "qbit_core.features.trackers.plan_tracker_replacement",
        "qbit_core.features.trackers.apply_tracker_replacement",
        "qbit_core.features.trackers.plan_passkey_rotation",
        "qbit_core.features.trackers.apply_tracker_passkey_replacement",
        "qbit_core.features.torrent_import.apply_torrent_import",
        "qbit_core.features.transfer.set_alternative_mode",
        "qbit_core.features.backup.plan_backup_restore",
        "qbit_core.features.backup.apply_backup_restore",
    }
    prefixes = ("plan_", "apply_", "delete_", "remove_", "edit_", "set_")
    offenders: set[str] = set()
    inspected = 0

    tui_files = production_python_files(Path(qbit_ops.tui.__file__).parent)
    assert tui_files, "expected at least one .py file under qbit_ops/tui/"

    for path in tui_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if not node.module.startswith("qbit_core"):
                continue
            for alias in node.names:
                inspected += 1
                name = f"{node.module}.{alias.name}"
                if name in allowed:
                    continue
                if path == state and name in allowed_in_state:
                    continue
                if alias.name.startswith(prefixes):
                    offenders.add(name)

    assert inspected, (
        "no `from qbit_core... import ...` was inspected at all -- the "
        "module filter no longer matches anything, so this guard is "
        "vacuous and would pass whatever the TUI imports"
    )
    assert not offenders, (
        "TUI modules import mutation-shaped names beyond the "
        f"sanctioned functions: {sorted(offenders)}"
    )


_CONNECTION_SETUP_MODULE = "qbit_core.features.connection_setup"
_DOMAIN_WRITER = "write_connection_env_file"
# Every way a module can put bytes on disk itself. A TUI module that
# called one of these would be a second implementation of the file
# mode and of the precedence warning -- the two things a divergence
# would land on.
_FILE_WRITING_CALLS = {"open", "write_text", "write_bytes", "mkdir"}


def _called_names(source: str) -> set[str]:
    tree = ast.parse(source)
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            names.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            names.add(node.func.attr)
    return names


def test_the_tui_writes_its_configuration_only_through_the_shared_domain() -> (
    None
):
    """Non-vacuous by construction: the scan must also *find* the domain
    writer imported, so a mis-rooted scan fails here instead of passing
    quietly."""
    importers: list[Path] = []
    offenders: dict[str, set[str]] = {}
    for path in _tui_module_files():
        source = path.read_text(encoding="utf-8")
        imports = _imported_names_by_module(source)
        if _DOMAIN_WRITER in imports.get(_CONNECTION_SETUP_MODULE, set()):
            importers.append(path)
        leaked = _called_names(source) & _FILE_WRITING_CALLS
        if leaked:
            offenders[str(path)] = leaked

    assert len(importers) == 1, (
        f"expected exactly one TUI module to import {_DOMAIN_WRITER}, "
        f"found {[str(path) for path in importers]}"
    )
    assert not offenders, (
        f"TUI modules writing files themselves: {offenders} -- the file "
        f"mode and the precedence warning live in {_CONNECTION_SETUP_MODULE}, "
        "and a second writer would diverge from them."
    )


def test_tui_module_discovery_is_recursive(tmp_path: Path) -> None:
    root = tmp_path / "tui"
    (root / "screens").mkdir(parents=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    (root / "screens" / "help.py").write_text("y = 2\n", encoding="utf-8")

    discovered = production_python_files(root)

    assert root / "screens" / "help.py" in discovered
    assert len(discovered) == 2


def test_import_scan_cannot_see_a_delete_value_reaching_build_bulk_plan() -> (
    None
):
    """Proof that AST-based import scanning is structurally blind to a
    value smuggled past `TuiController.build_bulk_plan`'s own typing --
    see `tests/test_tui_state.py::
    test_build_bulk_plan_refuses_a_delete_action_smuggled_past_typing`
    for the runtime guard that actually refuses it."""
    source = (
        "from qbit_ops.tui.state import TuiController\n\n"
        "def unsafe(controller: TuiController, torrent_hash: str) -> None:\n"
        "    controller.build_bulk_plan('delete', (torrent_hash,))\n"
    )
    imports = _imported_names_by_module(source)
    torrents_names = imports.get("qbit_core.features.torrents", set())
    assert not (torrents_names & _FORBIDDEN_TORRENTS_NAMES)
    assert torrents_names == set()


def _tui_calls_to(
    name: str,
) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, ast.Call]]:
    """Every call of `name` in the TUI, with the function it sits in."""
    return [
        (function, node)
        for path in _tui_module_files()
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func).split(".")[-1] == name
    ]


def test_a_plan_is_only_built_from_a_fresh_aim_read() -> None:
    """The listing kept between refreshes can hold a removed torrent or
    an old state: a preview plans from `FreshTorrentRead` alone. A call
    through a local alias of the planner is not seen."""
    planned = _tui_calls_to("build_bulk_action_plan_from_snapshot")
    assert planned
    for function, call in planned:
        annotations = {
            argument.arg: ast.unparse(argument.annotation)
            for argument in function.args.kwonlyargs
            if argument.annotation
        }
        assert (ast.unparse(call.args[0]), annotations.get("read")) == (
            "read.torrents",
            "FreshTorrentRead",
        )

    reads = _tui_calls_to("FreshTorrentRead")
    assert [function.name for function, _ in reads] == ["collect_aim_read"]
    (torrents,) = [k.value for k in reads[0][1].keywords if k.arg == "torrents"]
    assert ast.unparse(torrents) == "read_torrent_items(client)"
    # that name is the feature's read, and it asks the server every time
    assert qbit_ops.tui.state.read_torrent_items is read_torrent_items
    client = MagicMock()
    client.torrents_info.side_effect = [["first"], ["second"]]
    assert read_torrent_items(client) == ["first"]
    assert read_torrent_items(client) == ["second"]


def test_tui_state_module_never_imports_textual() -> None:
    """Must stay importable and testable without a terminal, unlike
    `app.py`."""
    # The file itself names no textual import, even inside a function.
    source = Path(qbit_ops.tui.state.__file__).read_text(encoding="utf-8")
    imports = _imported_names_by_module(source)
    assert not any(
        module == "textual" or module.startswith("textual.")
        for module in imports
    )
    # A fresh interpreter where `import textual` fails, indirect ones too.
    script = (
        "import sys; sys.modules['textual'] = None; import qbit_ops.tui.state"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr


def test_every_tui_bulk_action_is_classified_low_risk() -> None:
    """Cross-checks `TuiBulkAction` against `qbit_core`'s own
    `MutationRisk` classification, so the two can't drift independently."""
    for action in get_args(TuiBulkAction):
        operation = MutationOperation[f"TORRENTS_{action.upper()}"]
        assert MUTATION_RISK[operation] is MutationRisk.LOW, (
            f"TuiBulkAction {action!r} maps to {operation}, classified "
            f"{MUTATION_RISK[operation]} -- not LOW"
        )

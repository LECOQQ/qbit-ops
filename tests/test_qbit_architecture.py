"""Boundary-wide architecture guarantees for the qBittorrent extraction phase.

Mirrors `tests/test_layering.py`'s and `tests/test_qbit_boundary.py`'s
AST approach: compile-time guarantees, not just runtime tests, for the
claims this phase and the prior extraction phase make about
`qbit_core.qbit`.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

import qbit_core
import qbit_ops

PACKAGE_DIR = Path(qbit_ops.__file__).parent
CORE_DIR = Path(qbit_core.__file__).parent
BOUNDARY_DIR = CORE_DIR / "qbit"


def _all_production_files() -> list[Path]:
    """Every production file across both `qbit_ops` and `qbit_core`."""
    return _production_python_files(PACKAGE_DIR) + _production_python_files(
        CORE_DIR
    )


def _production_python_files(root: Path) -> list[Path]:
    return sorted(
        path for path in root.rglob("*.py") if "__pycache__" not in path.parts
    )


def _module_level_imported_roots(source: str) -> set[str]:
    """Return root module names imported at *module top level* only."""
    tree = ast.parse(source)
    roots: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _all_imported_modules(source: str) -> set[str]:
    """Return every imported module/name, at any nesting (module or
    deferred, inside functions), for a broader "ever imports" check."""
    tree = ast.parse(source)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_qbittorrentapi_import_is_confined_to_the_qbit_boundary() -> None:
    """`qbittorrentapi` must never be imported (module-level or deferred)
    outside `qbit_core/qbit/**` -- client construction and third-party
    exception knowledge live entirely in the boundary."""
    files = [
        path
        for path in _all_production_files()
        if BOUNDARY_DIR not in path.parents
    ]
    assert (
        files
    ), "expected at least one production module outside qbit_core/qbit/"
    assert any(
        path.name == "app.py" and path.parent.name == "cli" for path in files
    ), (
        "expected qbit_ops/cli/app.py to be part of the scanned set -- an "
        "empty or wrong scan would make this test vacuously pass"
    )

    offenders: dict[str, set[str]] = {}
    for path in files:
        modules = _all_imported_modules(path.read_text(encoding="utf-8"))
        leaked = {
            module
            for module in modules
            if module == "qbittorrentapi"
            or module.startswith("qbittorrentapi.")
        }
        if leaked:
            offenders[str(path)] = leaked

    assert (
        not offenders
    ), f"qbittorrentapi imported outside qbit_core/qbit/: {offenders}"


def test_qbit_boundary_files_are_the_only_ones_importing_qbittorrentapi() -> (
    None
):
    """Positive companion: confirm the boundary itself still does the
    import it is supposed to own (an empty allowlist would make the
    negative test above meaningless)."""
    client_source = (BOUNDARY_DIR / "client.py").read_text(encoding="utf-8")
    roots = _module_level_imported_roots(client_source)
    assert "qbittorrentapi" in roots


def test_no_production_module_imports_the_tests_package() -> None:
    """No file under `src/qbit_ops/` or `src/qbit_core/` may import `tests`
    or `tests.support` -- a production module depending on a test
    fixture would be inverted (tests depend on production, never the
    other way)."""
    files = _all_production_files()
    assert files

    offenders: list[str] = []
    for path in files:
        modules = _all_imported_modules(path.read_text(encoding="utf-8"))
        if any(
            module == "tests" or module.startswith("tests.")
            for module in modules
        ):
            offenders.append(str(path))

    assert not offenders, f"production modules importing tests/: {offenders}"


def test_client_construction_exists_in_exactly_two_documented_locations() -> (
    None
):
    """`qbit_core/qbit/client.py` (takes an explicit `QbitConfig`) and
    `qbit_ops/app_services.py` (zero-arg, loads `.env` then delegates)
    -- `qbit_ops.cli.error_boundary` only re-exports the latter."""
    defining_files: list[str] = []
    for path in _all_production_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.FunctionDef)
                and node.name == "create_qbit_client"
            ):
                defining_files.append(str(path))

    assert sorted(defining_files) == sorted(
        [
            str(BOUNDARY_DIR / "client.py"),
            str(PACKAGE_DIR / "app_services.py"),
        ]
    )


def test_credential_variable_names_are_written_once_in_the_config_module() -> (
    None
):
    """A text that names the variables the user must set is built from the
    constants of `qbit_core/config.py`, so it follows when a way to
    authenticate is added (#64)."""
    names = ("QBIT_USER", "QBIT_PASSWORD", "QBIT_API_KEY")
    offenders: list[str] = []
    for path in _all_production_files():
        if path == CORE_DIR / "config.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(
                node,
                (
                    ast.Module,
                    ast.ClassDef,
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                ),
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and any(name in node.value for name in names)
            ):
                offenders.append(f"{path.name}:{node.lineno}")

    assert not offenders, f"hardcoded credential variable names: {offenders}"


_MEASURES = frozenset(
    "size progress ratio dlspeed upspeed dl_limit up_limit downloaded "
    "uploaded seeding_time added_on completion_on last_activity".split()
)
# Attribute names no typed model of ours declares: `.size`, `.progress` or
# `.last_activity` are also snapshot and filter attributes.
_RAW_ONLY_ATTRIBUTES = frozenset(
    "dlspeed upspeed dl_limit up_limit added_on completion_on".split()
)
_NUMERIC_READERS = frozenset(
    "get_field_as_int get_field_as_float get_optional_int "
    "get_optional_float".split()
)
_READERS = _NUMERIC_READERS | frozenset(
    "get_field get_field_as_string get_optional_bool getattr get pop "
    "itemgetter attrgetter".split()
)


def _raw_measure_reads(source: str) -> list[tuple[str, str]]:
    """`(function, expression)` for every read of a torrent measure."""
    reads: list[tuple[str, str]] = []
    tree = ast.parse(source)
    aliases = {
        alias.asname: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname
    }

    def is_read(node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in _RAW_ONLY_ATTRIBUTES
        if isinstance(node, ast.Subscript):
            key = node.slice
            return isinstance(node.ctx, ast.Load) and (
                isinstance(key, ast.Constant) and key.value in _MEASURES
            )
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        name = getattr(func, "id", getattr(func, "attr", None))
        name = aliases.get(str(name), name)
        if name not in _READERS:
            return False
        keywords = [
            keyword.value
            for keyword in node.keywords
            if keyword.arg == "field_name"
        ]
        if any(
            isinstance(arg, ast.Constant) and arg.value in _MEASURES
            for arg in [*node.args, *keywords]
        ):
            return True
        # A numeric reader whose field cannot be read here is refused.
        field = keywords or node.args[1:2]
        return name in _NUMERIC_READERS and not any(
            isinstance(value, ast.Constant) for value in field
        )

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if is_read(node):
            reads.append((function, ast.unparse(node)))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    return reads


# Every admitted read, one exact entry per occurrence, with its reason.
_ADMITTED_READS: dict[tuple[str, str], tuple[str, ...]] = {
    # The model itself: the one place that turns raw values into measures.
    ("qbit_core/shared/torrent_states.py", "build_torrent_snapshot"): (
        "get_field_as_int(torrent, 'size')",
        "get_field_as_float(torrent, 'progress')",
        "get_field_as_float(torrent, 'ratio')",
        "get_field_as_int(torrent, 'dlspeed')",
        "get_field_as_int(torrent, 'upspeed')",
        "get_field_as_int(torrent, 'dl_limit')",
        "get_field_as_int(torrent, 'up_limit')",
        "get_optional_int(torrent, 'downloaded', sentinels=UNSET_NUMERIC)",
        "get_optional_int(torrent, 'uploaded', sentinels=UNSET_NUMERIC)",
        "get_optional_int(torrent, 'seeding_time', sentinels=UNSET_NUMERIC)",
    ),
    ("qbit_core/shared/torrent_states.py", "timestamp_field"): (
        "get_optional_int(torrent, field_name, sentinels=UNSET_TIMESTAMP)",
    ),
    ("qbit_core/shared/torrent_states.py", "is_completed_torrent"): (
        "get_field_as_float(torrent, 'progress')",
    ),
    # The filtering layer: reads optional values, never a default.
    ("qbit_core/shared/selection.py", "_matches_state"): (
        "get_optional_float(torrent, 'progress')",
    ),
    ("qbit_core/shared/selection.py", "_matches_measures"): (
        "get_optional_float(torrent, 'ratio', sentinels=UNSET_NUMERIC)",
        "get_optional_int(torrent, 'size', sentinels=UNSET_NUMERIC)",
        "get_optional_float(torrent, 'progress', sentinels=UNSET_NUMERIC)",
        "get_optional_int(torrent, 'uploaded', sentinels=UNSET_NUMERIC)",
        "get_optional_int(torrent, 'seeding_time', sentinels=UNSET_NUMERIC)",
    ),
    # The backup export artifact keeps the values qBittorrent sent.
    ("qbit_core/features/torrents.py", "list_torrents_with_trackers"): (
        "get_field_as_int(torrent, 'size')",
        "get_field_as_float(torrent, 'progress')",
        "get_field_as_float(torrent, 'ratio')",
    ),
    # Rows and reports already built from the model, not raw torrents.
    ("qbit_ops/cli/rendering.py", "_torrent_audit_row"): (
        "torrent['progress']",
        "torrent['ratio']",
    ),
    ("qbit_ops/cli/rendering.py", "_torrent_csv_row"): (
        "torrent['progress']",
        "torrent['ratio']",
    ),
    ("qbit_ops/cli/rendering.py", "print_torrent_details"): (
        "report['progress']",
        "report['ratio']",
        "report['size']",
        "report['added_on']",
        "report['added_on']",
    ),
    ("qbit_ops/cli/rendering.py", "print_search_results"): (
        "match['size']",
        "match['progress']",
        "match['ratio']",
        "match['progress']",
        "match['ratio']",
    ),
}


def test_torrent_measures_are_read_through_the_snapshot() -> None:
    """A raw read gives 0 for a value qBittorrent did not report. Not seen:
    `.size`, `.progress`, `.ratio` and the other attribute names a model also
    declares, a field name held in a variable outside the numeric readers,
    and a raw torrent unpacked or iterated as a mapping."""
    found = Counter(
        (path.relative_to(CORE_DIR.parent).as_posix(), function, expression)
        for path in _all_production_files()
        if BOUNDARY_DIR not in path.parents
        for function, expression in _raw_measure_reads(
            path.read_text(encoding="utf-8")
        )
    )
    admitted = Counter(
        (module, function, expression)
        for (module, function), expressions in _ADMITTED_READS.items()
        for expression in expressions
    )

    unadmitted = sorted((found - admitted).elements())
    assert unadmitted == [], "raw measure read: use TorrentSnapshot"
    stale = sorted((admitted - found).elements())
    assert stale == [], "admitted read that no longer exists"


@pytest.mark.parametrize(
    "read",
    [
        'get_field_as_int(torrent, "size")',
        'fields.get_field_as_float(torrent, "ratio")',
        "get_field_as_int(torrent, name)",
        'get_field(torrent, "downloaded")',
        'getattr(torrent, "added_on", 0)',
        'torrent.get("uploaded")',
        'torrent["completion_on"]',
        'itemgetter("seeding_time")',
        "torrent.upspeed",
        'get_field_as_int(torrent, field_name="size")',
        'get_field(item=torrent, field_name="size", default=0)',
        'from fields import get_field_as_int as read; read(torrent, "size")',
    ],
)
def test_every_form_of_raw_measure_read_is_seen(read: str) -> None:
    assert _raw_measure_reads(f"def use(torrent, name):\n    {read}\n")


_REQUEST_OPTION_NAMES = {"requests_args", "requests_params", "REQUESTS_ARGS"}


def test_request_options_are_set_only_in_the_client_module() -> None:
    """A request-level `auth=` is what keeps the API key off the scheme
    probe and off a netrc lookup. A second place that sets the request
    options (`requests_args`, `requests_params`) could drop it again."""
    offenders: list[str] = []
    for path in _all_production_files():
        if path == BOUNDARY_DIR / "client.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = {
                getattr(node, "id", None),
                getattr(node, "arg", None),
                getattr(node, "attr", None),
                node.value if isinstance(node, ast.Constant) else None,
            }
            if names & _REQUEST_OPTION_NAMES:
                offenders.append(str(path))

    assert not offenders, f"request options set outside client.py: {offenders}"

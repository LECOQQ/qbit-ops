"""Guard the tag/token normalization rule against re-duplication.

`qbit_core.shared.selection.normalize_tags` is the one split/strip/drop-
blank/de-duplicate implementation. The CLI's `validate_tag_names`
delegates to it instead of reimplementing the rule locally -- a private
copy already lived in `qbit_core.features.torrents` before this
consolidation.
"""

from __future__ import annotations

import ast
from pathlib import Path

import qbit_ops.cli.validation


def _reimplements_strip_dedupe(path: Path) -> bool:
    """Whether `path` calls `dict.fromkeys` itself instead of delegating.

    `dict.fromkeys` is the distinctive call the normalization rule is
    built from (see `normalize_tokens`); a module that calls it directly
    has reimplemented the rule rather than reused it.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "fromkeys"
        for node in ast.walk(tree)
    )


def test_cli_tag_validation_delegates_to_the_shared_normalizer() -> None:
    path = Path(qbit_ops.cli.validation.__file__)
    assert not _reimplements_strip_dedupe(path), (
        f"{path} reimplements strip/dedupe locally instead of calling "
        "qbit_core.shared.selection.normalize_tags"
    )


def test_cli_tags_are_stripped_and_deduplicated() -> None:
    raw_values = [" foo ", "bar", "", "foo", "  ", "baz "]
    cli_result = qbit_ops.cli.validation.validate_tag_names(raw_values)
    assert cli_result == ("foo", "bar", "baz")

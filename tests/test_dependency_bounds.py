"""Keep the dependency floors the code relies on in `pyproject.toml`."""

import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

_POETRY = tomllib.loads(
    (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(
        encoding="utf-8"
    )
)["tool"]["poetry"]


def _spec(declared: str | dict[str, str]) -> SpecifierSet:
    version = declared["version"] if isinstance(declared, dict) else declared
    return SpecifierSet("" if version == "*" else version)


@pytest.mark.parametrize(
    ("package", "oldest_wanted", "newest_refused"),
    [
        # API key authentication; `FORCE_SCHEME_FROM_HOST` is from 2021.5.21.
        ("qbittorrent-api", "2026.5.3", "2026.5.2"),
        # `PYTHON_DOTENV_DISABLED`, read by `qbit_ops.config`.
        ("python-dotenv", "1.2.0", "1.1.1"),
    ],
)
def test_runtime_dependency_floor(
    package: str, oldest_wanted: str, newest_refused: str
) -> None:
    spec = _spec(_POETRY["dependencies"][package])

    assert spec.contains(oldest_wanted)
    assert not spec.contains(newest_refused)


def test_pyyaml_is_a_development_dependency() -> None:
    assert "pyyaml" in _POETRY["group"]["dev"]["dependencies"]

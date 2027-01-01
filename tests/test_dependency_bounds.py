"""Keep the dependency floors the code relies on in `pyproject.toml`."""

import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

_POETRY = tomllib.loads(
    (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(
        encoding="utf-8"
    )
)["tool"]["poetry"]


def _spec(declared: str | dict[str, str]) -> SpecifierSet:
    version = declared["version"] if isinstance(declared, dict) else declared
    return SpecifierSet("" if version == "*" else version)


def _holds_floor(spec: SpecifierSet, floor: str) -> bool:
    """Whether `spec` refuses everything below `floor`; it may ask for more.

    `>=`, `~=`, `==` and `>` set such a bound when the lowest version they
    name is at or above the floor; `X.*` starts at the pre-releases of X. No
    other operator counts: `!=`, `<` and `<=` leave the older versions in,
    and `===` compares text.
    """
    return any(
        bound.operator in {">=", "~=", "==", ">"}
        and Version(bound.version.replace(".*", ".dev0")) >= Version(floor)
        for bound in spec
    )


@pytest.mark.parametrize(
    ("package", "floor"),
    [
        # `app_get_free_space_at_path`, the latest of the calls made: see
        # `make check-dist`.
        ("qbittorrent-api", "2026.10.0"),
        # Older ones lose a password ending in a backslash when a quoted
        # line follows it.
        ("python-dotenv", "1.2.3"),
        # The release the MCP tools are tried on.
        ("mcp", "2.4.0"),
    ],
)
def test_runtime_dependency_floor(package: str, floor: str) -> None:
    assert _holds_floor(_spec(_POETRY["dependencies"][package]), floor)


@pytest.mark.parametrize(
    ("declared", "holds"),
    [
        (">=1.2.0", True),
        (">=1.3,<2", True),
        (">=1.1.1", False),
        ("<2", False),
        ("*", False),
        ("~=1.3", True),
        ("~=1.1", False),
        ("==1.2.0", True),
        ("==1.3.*", True),
        ("==1.1.*", False),
        ("==1.2.*", False),
        (">1.2.0", True),
        (">1.1.9", False),
        ("!=1.1.0", False),
        ("<=2.0", False),
    ],
)
def test_a_floor_may_be_raised_and_never_lowered(
    declared: str, holds: bool
) -> None:
    assert _holds_floor(_spec(declared), "1.2.0") is holds


def test_pyyaml_is_a_development_dependency() -> None:
    assert "pyyaml" in _POETRY["group"]["dev"]["dependencies"]

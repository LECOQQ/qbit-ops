"""Each French file says which English version it translates."""

from __future__ import annotations

from pathlib import Path

import check_readme_translation as check
import pytest

ROOT = Path(__file__).resolve().parents[1]

PAGE = '---\ntitle: "Undo"\n---\n\n# Undo\n'
FRENCH_PAGE = (
    '---\ntitle: "Annuler"\ntranslation: reference/undo/\n---\n\n# Annuler\n'
)
INSTALL = "# Install\n\ncurl v0.4.0 # x-release-please-version\n"
FRENCH_INSTALL = (
    "---\ntranslation: INSTALL/\n---\n\n"
    "curl v0.4.0 # x-release-please-version\n"
)

ENGLISH = "# Title\n\nimage: x:0.4.0 # x-release-please-version\n"


def french(
    marker: str, body: str = "image: x:0.4.0 # x-release-please-version\n"
) -> str:
    return f"<!-- translates: README.md {marker} -->\n{body}"


def test_a_marker_matching_the_english_file_passes() -> None:
    assert check.problems(ENGLISH, french(check.fingerprint(ENGLISH))) == []


def test_a_missing_marker_fails_and_names_the_command() -> None:
    errors = check.problems(ENGLISH, "# Titre\n")
    assert any(check.UPDATE in e for e in errors)


def test_an_outdated_marker_fails_and_names_the_command() -> None:
    errors = check.problems(
        ENGLISH + "new line\n", french(check.fingerprint(ENGLISH))
    )
    assert any(check.UPDATE in e for e in errors)


def test_a_release_bump_alone_keeps_the_marker_valid() -> None:
    bumped = ENGLISH.replace("0.4.0", "0.5.0")
    body = "image: x:0.5.0 # x-release-please-version\n"
    assert (
        check.problems(bumped, french(check.fingerprint(ENGLISH), body)) == []
    )


def test_a_stale_version_in_the_translation_fails() -> None:
    body = "image: x:0.3.0 # x-release-please-version\n"
    errors = check.problems(ENGLISH, french(check.fingerprint(ENGLISH), body))
    assert any("x-release-please-version" in e for e in errors)


def test_the_repository_translation_is_current() -> None:
    assert check.main([]) == 0


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A README and two reference pages, each with an unmarked translation."""
    files = {
        "README.md": "# Title\n",
        "README.fr.md": "# Titre\n",
        "docs/index.md": "# Home\n",
        "docs/INSTALL.md": INSTALL,
        "docs/reference/undo.md": PAGE,
        "docs/tui/index.md": PAGE,
        "docs/fr/index.md": "# Accueil\n",
        "docs/fr/installer.md": FRENCH_INSTALL,
        "docs/fr/reference/annuler.md": FRENCH_PAGE,
        "docs/fr/tui/index.md": "---\ntranslation: tui/\n---\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def failures(root: Path, capsys: pytest.CaptureFixture[str]) -> str:
    assert check.main([], root) == 1
    return capsys.readouterr().err


def test_update_marks_each_page_after_its_front_matter(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "annuler.md must carry" in failures(site, capsys)

    assert check.main(["--update"], site) == 0
    assert check.main(["--update"], site) == 0

    page = (site / "docs/fr/reference/annuler.md").read_text(encoding="utf-8")
    marker = (
        "<!-- translates: docs/reference/undo.md "
        f"{check.fingerprint(PAGE)} -->\n"
    )
    assert page == FRENCH_PAGE.replace("---\n\n", f"---\n{marker}\n")
    readme = (site / "README.fr.md").read_text(encoding="utf-8")
    assert readme.startswith("<!-- translates: README.md ")
    assert check.main([], site) == 0


@pytest.mark.parametrize(
    "name", ["README.md", "docs/INSTALL.md", "docs/reference/undo.md"]
)
def test_an_english_change_alone_fails_and_names_the_file(
    site: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    check.main(["--update"], site)
    with (site / name).open("a", encoding="utf-8") as english:
        english.write("A new sentence.\n")

    said = failures(site, capsys)

    assert f"{name} is now " in said
    assert check.UPDATE in said


def test_a_stale_version_in_a_page_fails(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    check.main(["--update"], site)
    page = site / "docs/INSTALL.md"
    page.write_text(INSTALL.replace("0.4.0", "0.5.0"), encoding="utf-8")

    assert "differ between docs/INSTALL.md" in failures(site, capsys)


@pytest.mark.parametrize(
    "name",
    [
        "docs/reference/peers.md",
        "docs/tui/peers.md",
        "docs/COMMANDS.md",
        "docs/MCP.md",
    ],
)
def test_a_reference_page_without_a_french_one_fails(
    site: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    check.main(["--update"], site)
    (site / name).write_text(PAGE, encoding="utf-8")

    assert f"{name} has no French page" in failures(site, capsys)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("docs/fr/pairs.md", "# Pairs\n"),
        ("docs/fr/reference/pairs.md", "---\ntitle: x\n---\n"),
        (
            "docs/fr/reference/pairs.md",
            "---\ntranslation: reference/peers/\n---\n",
        ),
        ("docs/fr/accueil.md", "---\ntranslation: index/\n---\n"),
        (
            "docs/fr/reference/pairs.md",
            "# Pairs\n\ntranslation: reference/undo/\n",
        ),
    ],
    ids=["no-head", "no-line", "gone", "not-reference", "line-in-the-body"],
)
def test_a_french_page_without_an_english_one_fails(
    site: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    text: str,
) -> None:
    check.main(["--update"], site)
    (site / name).write_text(text, encoding="utf-8")

    assert f"{name} translates no English" in failures(site, capsys)

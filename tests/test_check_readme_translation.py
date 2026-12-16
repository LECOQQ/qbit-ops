"""README.fr.md says which README.md it translates."""

from __future__ import annotations

from pathlib import Path

import check_readme_translation as check

ROOT = Path(__file__).resolve().parents[1]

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
    english = (ROOT / "README.md").read_text(encoding="utf-8")
    translated = (ROOT / "README.fr.md").read_text(encoding="utf-8")
    assert check.problems(english, translated) == []

"""The French signs get their no-break space, and code keeps its own."""

from __future__ import annotations

from pathlib import Path

import french_spaces
import pytest

NBSP = "\u00a0"


@pytest.mark.parametrize(
    ("plain", "fixed"),
    [
        ("Voici : la suite", f"Voici{NBSP}: la suite"),
        ("un ; deux ? trois !", f"un{NBSP}; deux{NBSP}? trois{NBSP}!"),
        ("« mot ».", f"«{NBSP}mot{NBSP}»."),
        ("fin de ligne :\nsuite", f"fin de ligne{NBSP}:\nsuite"),
        ("vu `a : b` : ici", f"vu `a : b`{NBSP}: ici"),
        ("```bash\nx : y\n```\n", "```bash\nx : y\n```\n"),
        ("- puce\n\n  ```bash\n  x ; y\n  ```\n", None),
        ("voir ![image](a.svg)", None),
        ("| a |\n| :--- |", None),
        ('title: "Titre"', None),
    ],
)
def test_the_spaces_french_needs(plain: str, fixed: str | None) -> None:
    assert french_spaces.fix(plain) == (plain if fixed is None else fixed)


def test_a_page_is_fixed_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    page = tmp_path / "page.md"
    page.write_text("Voici : la suite\n", encoding="utf-8")

    assert french_spaces.main([str(page)]) == 0
    assert french_spaces.main([str(page)]) == 0

    assert page.read_text(encoding="utf-8") == f"Voici{NBSP}: la suite\n"
    assert capsys.readouterr().out == f"french_spaces: fixed {page}\n"

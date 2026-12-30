"""Tests for scripts/check_site_files.py, on throwaway built sites."""

from __future__ import annotations

import subprocess
from pathlib import Path

import check_site_files as csf
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SITE_URL = "https://lecoqq.github.io/qbit-ops/"
PAGE = "recipes/space/index.html"


def _site(root: Path, body: str) -> Path:
    for name in ("assets/a.webp", "assets/a b.webp"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"picture")
    page = root / PAGE
    page.parent.mkdir(parents=True)
    page.write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "body",
    [
        '<video poster="../../../assets/a.webp"></video>',
        '<video src="../../assets/gone.mp4"></video>',
        '<video><source src="../../assets/gone.mp4"></video>',
        '<img src="/assets/a.webp">',
        '<img src="/qbit-ops/assets/gone.webp"/>',
        f'<img src="{SITE_URL}assets/gone.webp">',
        '<img src="//lecoqq.github.io/assets/a.webp">',
        '<img src="../../assets">',
        '<img src="">',
        "<img src>",
        '<img srcset="../../assets/a.webp 1x, ../../assets/gone.webp 2x">',
        '<picture><source srcset="../../assets/gone.webp"></picture>',
    ],
)
def test_a_file_the_page_asks_for_and_the_site_lacks_is_named(
    tmp_path: Path, body: str
) -> None:
    ((page, _),) = csf.missing_files(_site(tmp_path, body), SITE_URL)

    assert page == PAGE


@pytest.mark.parametrize(
    "body",
    [
        '<video poster="/qbit-ops/assets/a.webp" src="../../assets/a.webp">',
        '<img src="/qbit-ops/assets/a.webp">',
        f'<img src="{SITE_URL}assets/a.webp?v=2#top">',
        '<img src=" ../../assets/a%20b.webp ">',
        '<img srcset="../../assets/a.webp 1x,../../assets/a.webp 2x">',
        '<img srcset="data:image/png;base64,AAAA 1x, ../../assets/a.webp 2x">',
        '<img src="data:image/png;base64,AAAA">',
        '<img src="https://img.shields.io/badge.svg">',
        '<a href="../../gone/">a link is the builder\'s to check</a>',
    ],
)
def test_a_page_whose_files_are_all_there_passes(
    tmp_path: Path, body: str
) -> None:
    assert csf.missing_files(_site(tmp_path, body), SITE_URL) == []


def test_the_run_fails_on_a_missing_file_and_passes_without(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = _site(tmp_path / "broken", '<img src="gone.webp">')
    whole = _site(tmp_path / "whole", '<img src="/qbit-ops/assets/a.webp">')

    assert csf.main([str(broken)]) == 1
    assert PAGE in capsys.readouterr().out
    assert csf.main([str(whole)]) == 0


@pytest.mark.parametrize("built", ["absent", "empty", "no page"])
def test_a_build_without_a_page_fails(tmp_path: Path, built: str) -> None:
    site = tmp_path / "site"
    if built != "absent":
        site.mkdir()
    if built == "no page":
        (site / "search.json").write_text("{}", encoding="utf-8")

    assert csf.main([str(site)]) == 1


def test_make_site_checks_the_files_of_what_it_built() -> None:
    build, check = subprocess.run(
        ["make", "--no-print-directory", "-n", "site"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert build.endswith("build --clean --strict")
    assert check == "python3 scripts/check_site_files.py"

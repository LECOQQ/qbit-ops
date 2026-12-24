"""Test the Homebrew formula bumper.

The property that matters is negative: the script must rewrite the
formula's own `url`/`sha256` and **never** a `resource` block's. Those
pin the dependency closure, and silently repointing one at qbit-ops'
own tarball would produce a formula that still installs -- with a
dependency replaced by the wrong archive.
"""

import hashlib
import http.client
import io
import json
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path

import pytest

from scripts.bump_homebrew_formula import BumpError, bump, main

NEW_URL = (
    "https://files.pythonhosted.org/packages/aa/bb/cc/qbit_ops-9.9.9.tar.gz"
)
NEW_SHA = "9" * 64

FORMULA = """class QbitOps < Formula
  include Language::Python::Virtualenv

  desc "Tiny qBittorrent CLI"
  url "https://files.pythonhosted.org/packages/old/qbit_ops-0.4.0.tar.gz"
  sha256 "4ffd3bd3a6e9c952c6a0a3ecc773e70368e9c1a88e94144b95b2e3d7fccc1472"
  license "MIT"

  resource "rich" do
    url "https://files.pythonhosted.org/packages/rich/rich-15.0.0.tar.gz"
    sha256 "aaaa000000000000000000000000000000000000000000000000000000000000"
  end

  resource "typer" do
    url "https://files.pythonhosted.org/packages/typer/typer-1.0.0.tar.gz"
    sha256 "bbbb000000000000000000000000000000000000000000000000000000000000"
  end
end
"""


def _bumped() -> str:
    updated, changed = bump(FORMULA, url=NEW_URL, sha256=NEW_SHA)
    assert changed is True
    return updated


# --- The formula's own coordinates move ------------------------------------


def test_the_formula_url_and_sha_are_rewritten() -> None:
    updated = _bumped()

    assert f'url "{NEW_URL}"' in updated
    assert f'sha256 "{NEW_SHA}"' in updated


def test_indentation_survives() -> None:
    """A formula Homebrew cannot parse is worse than one out of date."""
    updated = _bumped()

    assert f'  url "{NEW_URL}"' in updated
    assert f'  sha256 "{NEW_SHA}"' in updated


# --- The resource blocks do not ---------------------------------------------


def test_no_resource_url_is_touched() -> None:
    updated = _bumped()

    assert "rich/rich-15.0.0.tar.gz" in updated
    assert "typer/typer-1.0.0.tar.gz" in updated


def test_no_resource_sha_is_touched() -> None:
    updated = _bumped()

    assert "aaaa" + "0" * 60 in updated
    assert "bbbb" + "0" * 60 in updated


def test_exactly_two_lines_change() -> None:
    """Counted rather than asserted per-line: a rewrite that also touched
    something unnamed would pass every check above."""
    updated = _bumped()

    before = FORMULA.splitlines()
    after = updated.splitlines()
    assert len(before) == len(after)
    pairs = zip(before, after, strict=True)
    differing = [i for i, (a, b) in enumerate(pairs) if a != b]
    assert len(differing) == 2


# --- Idempotence and refusal ------------------------------------------------


def test_rerunning_reports_no_change() -> None:
    """Or the release workflow would push an empty commit each run."""
    once, _ = bump(FORMULA, url=NEW_URL, sha256=NEW_SHA)
    twice, changed = bump(once, url=NEW_URL, sha256=NEW_SHA)

    assert changed is False
    assert twice == once


def test_a_formula_without_top_level_coordinates_is_refused() -> None:
    """Guessing would edit the first resource instead."""
    resource_only = (
        'class X < Formula\n  resource "a" do\n    url "u"\n'
        '    sha256 "s"\n  end\nend\n'
    )

    with pytest.raises(BumpError, match="shape changed"):
        bump(resource_only, url=NEW_URL, sha256=NEW_SHA)


def test_the_script_is_executable() -> None:
    script = Path(__file__).resolve().parent.parent / "scripts"
    path = script / "bump_homebrew_formula.py"
    assert path.stat().st_mode & 0o111, f"{path} must be executable"


def test_the_manual_bump_updates_brew_before_running_the_script() -> None:
    root = Path(__file__).resolve().parent.parent
    guide = (root / "docs" / "DEVELOPMENT.md").read_text(encoding="utf-8")
    section = guide.split("\n### Homebrew tap\n", 1)[1].split("\n## ", 1)[0]
    lines = section.split("```bash\n", 1)[1].split("```", 1)[0].splitlines()
    script = next(
        number
        for number, line in enumerate(lines)
        if "bump_homebrew_formula.py" in line
    )

    assert "brew update" in lines[:script]


# --- Exit status through the entry point -------------------------------------


def _formula_file(tmp_path: Path, text: str = FORMULA) -> Path:
    path = tmp_path / "qbit-ops.rb"
    path.write_text(text, encoding="utf-8")
    return path


def _pypi_answers(monkeypatch: pytest.MonkeyPatch, answer: object) -> None:
    """Serve `answer` for any PyPI request: bytes, or an error to raise."""

    def urlopen(endpoint: str, timeout: float) -> io.BytesIO:
        if isinstance(answer, BaseException):
            raise answer
        assert isinstance(answer, bytes)
        return io.BytesIO(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://pypi", code, "", Message(), None)


def _listing(*kinds: str) -> bytes:
    entries = [
        {"packagetype": kind, "url": NEW_URL, "digests": {"sha256": NEW_SHA}}
        for kind in kinds
    ]
    return json.dumps({"urls": entries}).encode()


def test_a_listed_release_is_written_with_status_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    formula = _formula_file(tmp_path)
    _pypi_answers(monkeypatch, _listing("bdist_wheel", "sdist"))

    assert main([str(formula), "--version", "v9.9.9"]) == 0
    assert f'url "{NEW_URL}"' in formula.read_text(encoding="utf-8")


def test_a_release_pypi_does_not_list_yet_exits_75(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    formula = _formula_file(tmp_path)
    _pypi_answers(monkeypatch, _http_error(404))

    assert main([str(formula), "--version", "9.9.9"]) == 75
    assert formula.read_text(encoding="utf-8") == FORMULA


@pytest.mark.parametrize(
    "answer",
    [
        _http_error(500),
        _http_error(403),
        urllib.error.URLError("no route"),
        TimeoutError(),
        http.client.IncompleteRead(b""),
        b"<html>proxy</html>",
        b"[]",
        b'{"urls": null}',
        b'{"urls": [{"packagetype": "sdist"}]}',
        _listing("bdist_wheel"),
    ],
)
def test_every_other_failure_exits_1_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    formula = _formula_file(tmp_path)
    _pypi_answers(monkeypatch, answer)

    assert main([str(formula), "--version", "9.9.9"]) == 1
    assert formula.read_text(encoding="utf-8") == FORMULA


def _sdist_entry(**changed: object) -> bytes:
    entry = {
        "packagetype": "sdist",
        "url": NEW_URL,
        "digests": {"sha256": NEW_SHA},
        "yanked": False,
    }
    return json.dumps({"urls": [entry | changed]}).encode()


@pytest.mark.parametrize(
    "changed",
    [
        {"url": NEW_URL.replace("files.pythonhosted.org", "files.invalid")},
        {"url": NEW_URL.replace("https:", "http:")},
        {"url": NEW_URL.replace("9.9.9.tar.gz", "9.9.8.tar.gz")},
        {"url": NEW_URL.replace("qbit_ops-", "other-")},
        {"url": NEW_URL.replace("/cc/", '/cc#{system "x"}/')},
        {"url": NEW_URL + '"'},
        {"url": None},
        {"digests": {"sha256": "9" * 63}},
        {"digests": {"sha256": "g" * 64}},
        {"digests": {"sha256": NEW_SHA + "\n"}},
        {"yanked": True},
    ],
)
def test_an_sdist_pypi_did_not_give_as_expected_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: dict[str, object]
) -> None:
    formula = _formula_file(tmp_path)
    _pypi_answers(monkeypatch, _sdist_entry(**changed))

    assert main([str(formula), "--version", "9.9.9"]) == 1
    assert formula.read_text(encoding="utf-8") == FORMULA


def test_a_release_pypi_does_not_list_says_what_to_do(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _pypi_answers(monkeypatch, _http_error(404))

    assert main([str(_formula_file(tmp_path)), "--version", "9.9.9"]) == 75
    assert "Publish the release before bumping" in capsys.readouterr().err


def test_a_formula_of_another_shape_exits_1_not_75(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    formula = _formula_file(tmp_path, "class X < Formula\nend\n")
    _pypi_answers(monkeypatch, _listing("sdist"))

    assert main([str(formula), "--version", "9.9.9"]) == 1


def test_a_missing_formula_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pypi_answers(monkeypatch, _listing("sdist"))

    assert main([str(tmp_path / "none.rb"), "--version", "9.9.9"]) == 1


@pytest.mark.parametrize("lone", [["--url", "u"], ["--sha256", "s"]])
def test_bad_arguments_exit_2(tmp_path: Path, lone: list[str]) -> None:
    formula = _formula_file(tmp_path)

    with pytest.raises(SystemExit) as exit_:
        main([str(formula), "--version", "9.9.9", *lone])

    assert exit_.value.code == 2


# --- Never back to an older release ------------------------------------------


@pytest.mark.parametrize(
    ("current", "older"), [("0.4.0", "v0.3.9"), ("0.10.0", "0.9.0")]
)
def test_an_older_release_never_replaces_a_newer_formula(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    current: str,
    older: str,
) -> None:
    text = FORMULA.replace("qbit_ops-0.4.0", f"qbit_ops-{current}")
    formula = _formula_file(tmp_path, text)
    _pypi_answers(monkeypatch, _listing("sdist"))

    assert main([str(formula), "--version", older]) == 0
    assert formula.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("version", ["9.9", "9.9.9rc1", "latest"])
def test_a_version_of_another_form_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    formula = _formula_file(tmp_path)
    _pypi_answers(monkeypatch, _listing("sdist"))

    assert main([str(formula), "--version", version]) == 1
    assert formula.read_text(encoding="utf-8") == FORMULA


# --- PyPI serving what was built ---------------------------------------------

SDIST = "qbit_ops-9.9.9.tar.gz"
WHEEL = "qbit_ops-9.9.9-py3-none-any.whl"


def _dist_listing(**files: str) -> bytes:
    """PyPI's listing of 9.9.9, each file holding the given content."""
    entries = [
        {
            "filename": name,
            "packagetype": "sdist" if name == SDIST else "bdist_wheel",
            "url": NEW_URL,
            "digests": {"sha256": hashlib.sha256(content.encode()).hexdigest()},
        }
        for name, content in files.items()
    ]
    return json.dumps({"urls": entries}).encode()


def _built(tmp_path: Path, **files: str) -> Path:
    folder = tmp_path / "dist"
    folder.mkdir()
    for name, content in files.items():
        (folder / name).write_text(content)
    return folder


@pytest.mark.parametrize(
    ("listed", "status", "said"),
    [
        ({SDIST: "s", WHEEL: "w"}, 0, ""),
        ({SDIST: "s", WHEEL: "other"}, 1, f"{WHEEL} on PyPI is not"),
        ({SDIST: "s"}, 75, f"{WHEEL} is built but not on PyPI"),
        ({}, 75, f"{SDIST} is built but not on PyPI"),
        ({SDIST: "other"}, 1, f"{SDIST} on PyPI is not"),
        ({"extra.whl": "e"}, 1, "extra.whl is on PyPI but not built"),
        (
            {SDIST: "s", WHEEL: "w", "extra.whl": "e"},
            1,
            "extra.whl is on PyPI but not built",
        ),
    ],
)
def test_a_bump_needs_pypi_to_serve_exactly_the_files_built(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    listed: dict[str, str],
    status: int,
    said: str,
) -> None:
    formula = _formula_file(tmp_path)
    built = _built(tmp_path, **{SDIST: "s", WHEEL: "w"})
    _pypi_answers(monkeypatch, _dist_listing(**listed))
    argv = [str(formula), "--version", "9.9.9", "--dist", str(built)]

    assert main(argv) == status
    assert said in capsys.readouterr().err
    assert (formula.read_text(encoding="utf-8") == FORMULA) is (status != 0)


def test_a_file_pypi_lists_twice_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    formula = _formula_file(tmp_path)
    built = _built(tmp_path, **{SDIST: "s"})
    urls = json.loads(_dist_listing(**{SDIST: "s"}))["urls"]
    _pypi_answers(monkeypatch, json.dumps({"urls": urls * 2}).encode())
    argv = [str(formula), "--version", "9.9.9", "--dist", str(built)]

    assert main(argv) == 1
    assert "twice" in capsys.readouterr().err
    assert formula.read_text(encoding="utf-8") == FORMULA


@pytest.mark.parametrize(
    ("answer", "status"),
    [(_http_error(404), 75), (b'{"urls": [{}]}', 1), (b'{"urls": null}', 1)],
)
def test_files_pypi_cannot_show_are_not_taken_as_equal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: object,
    status: int,
) -> None:
    formula = _formula_file(tmp_path)
    _pypi_answers(monkeypatch, answer)
    built = _built(tmp_path, **{SDIST: "s"})
    argv = [str(formula), "--version", "9.9.9", "--dist", str(built)]

    assert main(argv) == status
    assert formula.read_text(encoding="utf-8") == FORMULA


# --- Judging a formula rendered elsewhere ------------------------------------

ADDED = (
    '  resource "markdown-it-py" do\n'
    '    url "https://files.pythonhosted.org/packages/m/'
    'markdown_it_py-4.0.0.tar.gz"\n'
    f'    sha256 "{"c" * 64}"\n'
    "  end\n\n"
)
INSTALL = "  def install\n    virtualenv_install_with_resources\n  end\nend\n"
TAP_FORMULA = FORMULA.replace("  end\nend\n", f"  end\n\n{INSTALL}")


def _judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rendered: str
) -> int:
    """The formula takes the very bytes judged, or keeps its own."""
    formula = _formula_file(tmp_path, TAP_FORMULA)
    handed = tmp_path / "rendered.rb"
    handed.write_bytes(rendered.encode())
    _pypi_answers(monkeypatch, _listing("sdist"))
    argv = [str(formula), "--version", "9.9.9", "--rendered", str(handed)]
    status = main(argv)
    taken = rendered if status == 0 else TAP_FORMULA
    assert formula.read_bytes() == taken.encode()
    return status


def _rendered(old: str = "", new: str = "") -> str:
    """The tap's formula moved to 9.9.9, then `old` replaced by `new`."""
    moved, _ = bump(TAP_FORMULA, url=NEW_URL, sha256=NEW_SHA)
    assert old in moved
    return moved.replace(old, new, 1) if old else moved


RICH = TAP_FORMULA[
    TAP_FORMULA.index('  resource "rich"') : TAP_FORMULA.index(
        '  resource "typer"'
    )
]


@pytest.mark.parametrize(
    "rendered",
    [
        _rendered(),
        _rendered(RICH, RICH + ADDED),
        _rendered("rich-15.0.0", "rich-15.1.0"),
        _rendered(RICH, ""),
    ],
    ids=["unchanged", "added", "bumped", "removed"],
)
def test_a_formula_that_moved_its_resources_only_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rendered: str
) -> None:
    assert _judge(tmp_path, monkeypatch, rendered) == 0


@pytest.mark.parametrize(
    "rendered",
    [
        TAP_FORMULA,
        _rendered("aa/bb/cc", "aa/bb/dd"),
        _rendered(NEW_SHA, "8" * 64),
        _rendered('  license "MIT"\n', '  license "MIT"\n  system "x"\n'),
        _rendered(
            "    virtualenv_install_with_resources\n",
            '    system "x"\n    virtualenv_install_with_resources\n',
        ),
        _rendered("  end\n\n", '    system "x"\n  end\n\n'),
        _rendered("files.pythonhosted.org/packages/rich", "x.invalid/rich"),
        _rendered("rich-15.0.0.tar.gz", "rich-15.0.0.tar.gz#{`id`}"),
        _rendered("rich-15.0.0", "typer-15.0.0"),
        _rendered("rich-15.0.0", "rich_click-15.0.0"),
        _rendered('"rich" do', '"ric" do'),
        _rendered(RICH, RICH + "  end\n\n"),
        _rendered(RICH, RICH + "  # a comment\n"),
        _rendered(RICH, "").replace(
            "  def install\n", f"  def install\n{RICH}"
        ),
        _rendered("\n  def install", "\r  def install"),
    ],
    ids=[
        "not-moved",
        "other-url",
        "other-sha",
        "class-body",
        "install",
        "inside-a-block",
        "other-host",
        "interpolation",
        "other-package",
        "longer-name",
        "shorter-name",
        "stray-end",
        "stray-comment",
        "block-moved",
        "carriage-return",
    ],
)
def test_a_formula_that_moved_anything_else_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rendered: str
) -> None:
    assert _judge(tmp_path, monkeypatch, rendered) == 1


def test_a_refused_formula_says_how_to_recover_from_a_moved_tap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _judge(tmp_path, monkeypatch, _rendered("class ", "class  ")) == 1
    assert "dispatch again from the tag" in capsys.readouterr().err


def test_a_formula_past_the_release_takes_nothing_from_the_file_handed_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = TAP_FORMULA.replace("qbit_ops-0.4.0", "qbit_ops-10.0.0")
    formula = _formula_file(tmp_path, text)
    handed = tmp_path / "rendered.rb"
    handed.write_text(_rendered('  license "MIT"\n', '  system "x"\n'))
    _pypi_answers(monkeypatch, _listing("sdist"))
    argv = [str(formula), "--version", "9.9.9", "--rendered", str(handed)]

    assert main(argv) == 0
    assert formula.read_text(encoding="utf-8") == text


def test_a_check_of_a_rendered_formula_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    formula = _formula_file(tmp_path, TAP_FORMULA)
    handed = tmp_path / "rendered.rb"
    handed.write_text(_rendered())
    _pypi_answers(monkeypatch, _listing("sdist"))
    argv = [str(formula), "--version", "9.9.9", "--rendered", str(handed)]

    assert main([*argv, "--check"]) == 0
    assert formula.read_text(encoding="utf-8") == TAP_FORMULA


def test_a_formula_is_not_judged_without_the_release_from_pypi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    formula = _formula_file(tmp_path, TAP_FORMULA)
    _pypi_answers(monkeypatch, _http_error(404))
    argv = [str(formula), "--version", "9.9.9", "--rendered", str(formula)]

    assert main(argv) == 75


# --- The formula trailing PyPI -----------------------------------------------


def _project(
    releases: dict[str, float],
    *,
    packagetype: str = "sdist",
    yanked: bool = False,
) -> bytes:
    """PyPI's project listing, each release uploaded that many hours ago."""
    listed = {}
    for version, hours in releases.items():
        uploaded = datetime.now(UTC) - timedelta(hours=hours)
        listed[version] = [
            {
                "packagetype": packagetype,
                "yanked": yanked,
                "upload_time_iso_8601": uploaded.isoformat().replace(
                    "+00:00", "Z"
                ),
            }
        ]
    return json.dumps({"releases": listed}).encode()


def _lag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: object,
    text: str = FORMULA,
) -> int:
    formula = _formula_file(tmp_path, text)
    _pypi_answers(monkeypatch, answer)
    status = main([str(formula), "--max-lag-hours", "24"])
    assert formula.read_text(encoding="utf-8") == text
    return status


@pytest.mark.parametrize(
    ("listing", "status"),
    [
        (_project({"0.4.0": 500}), 0),
        (_project({"0.3.0": 500}), 0),
        (_project({"0.4.0": 500, "0.5.0": 23}), 0),
        (_project({"0.4.0": 500, "0.5.0": 25}), 3),
        # A release an hour old does not hide the one missed before it.
        (_project({"0.5.0": 48, "0.6.0": 1}), 3),
        (_project({"0.5.0": 48}, yanked=True), 0),
        (_project({"0.5.0": 48}, packagetype="bdist_wheel"), 0),
        (_project({"0.5.0rc1": 48, "0.5.0.post1": 48}), 0),
        (b'{"releases": {"0.5.0": []}}', 0),
    ],
)
def test_the_lag_check_fails_only_on_a_release_missed_for_a_day(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listing: bytes,
    status: int,
) -> None:
    assert _lag(tmp_path, monkeypatch, listing) == status


def test_the_lag_check_orders_releases_as_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = FORMULA.replace("qbit_ops-0.4.0", "qbit_ops-0.9.0")

    assert _lag(tmp_path, monkeypatch, _project({"0.10.0": 48}), text) == 3


@pytest.mark.parametrize(
    "answer",
    [
        _http_error(500),
        urllib.error.URLError("no route"),
        b"{}",
        b'{"releases": []}',
        b'{"releases": {"0.5.0": null}}',
        b'{"releases": {"0.5.0": [{"packagetype": "sdist"}]}}',
        b'{"releases": {"0.5.0": [{"packagetype": "sdist", "yanked": false,'
        b' "upload_time_iso_8601": "2026-01-01T00:00:00"}]}}',
    ],
)
def test_a_lag_check_that_cannot_read_pypi_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    assert _lag(tmp_path, monkeypatch, answer) == 1


def test_a_lag_check_on_a_formula_of_another_shape_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = FORMULA.replace("qbit_ops-0.4.0.tar.gz", "main.zip")

    assert _lag(tmp_path, monkeypatch, _project({"0.5.0": 48}), text) == 1

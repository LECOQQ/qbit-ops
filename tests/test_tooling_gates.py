"""Keep the development gates wired: what a script checks only counts if a
target, a hook and the CI actually run it.

The Makefile is read as text, or dry-run with `make -n` (nothing executes).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from check_commit_subject import MAX_SUBJECT, violation
from check_tool_versions import check

from tests.support import without_comments

REPO_ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = REPO_ROOT / "Makefile"


def _dry_run(target: str) -> list[str]:
    result = subprocess.run(
        ["make", "-n", target],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


def test_check_fast_runs_every_gate_of_check_but_the_tui_block() -> None:
    """A gate added to `check` reaches `check-fast`: the two commands differ
    only by the pytest line."""
    gates = [line for line in _dry_run("check") if "pytest" not in line]
    fast_gates = [
        line for line in _dry_run("check-fast") if "pytest" not in line
    ]

    assert fast_gates == gates
    assert any("check_tool_versions.py" in line for line in fast_gates)


def test_check_fast_leaves_out_only_the_tui_block() -> None:
    pytest_lines = [line for line in _dry_run("check-fast") if "pytest" in line]

    assert len(pytest_lines) == 1
    assert "not tui" in pytest_lines[0]
    assert all("not tui" not in line for line in _dry_run("check"))


def test_every_tool_image_is_pinned_by_tag_and_digest() -> None:
    """`latest` and `stable` move under a green build; a digest does not, and
    Renovate reads the `# renovate:` line above it to move it deliberately."""
    text = MAKEFILE.read_text(encoding="utf-8")

    versions = re.findall(
        r"^(?P<comment># renovate: .+\n)?(?P<name>[A-Z_]+_VERSION) :="
        r" (?P<value>\S+)$",
        text,
        re.MULTILINE,
    )
    images = re.findall(r"^[A-Z_]+_IMAGE :=\s*(\S+)$", text, re.MULTILINE)

    assert images, "no tool image found in the Makefile"
    for image in images:
        assert re.fullmatch(r"[\w./-]+:\$\([A-Z_]+_VERSION\)", image), image
    image_versions = {
        match.group(1)
        for image in images
        if (match := re.search(r"\$\(([A-Z_]+)\)", image))
    }
    pinned = {name: (comment, value) for comment, name, value in versions}
    for name in image_versions:
        comment, value = pinned[name]
        assert re.search(r"@sha256:[a-f0-9]{64}$", value), name
        assert comment.startswith("# renovate: datasource=docker"), name


def test_image_scan_runs_hadolint_then_trivy_on_the_built_image() -> None:
    recipe = " ".join(_dry_run("image-scan"))

    assert recipe.index("hadolint") < recipe.index("trivy")
    assert "docker build" in recipe
    assert "--exit-code 0" in recipe  # report only: Renovate moves the base


def test_the_ci_image_job_runs_the_image_scan() -> None:
    workflow = without_comments(
        (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )
    )
    job = workflow.split("\n  image:\n", 1)[1].split("\n  integration:", 1)[0]

    assert "run: make image-scan" in job


def test_the_dockerfile_installs_from_the_lock_and_ships_no_pip() -> None:
    """The image properties `make check-image` does not look at."""
    text = without_comments(
        (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    ).replace("\\\n", " ")
    builder, runtime = text.split("AS runtime", 1)

    assert re.findall(r"\bpip install (.+?) +&&", builder) == [
        '"poetry==$(cat .poetry-version)"',
        "--no-deps dist/*.whl",
    ]
    assert "poetry build --format wheel" in builder
    assert 'poetry install --only main --no-root --extras "tui"' in builder
    assert "pip uninstall --yes pip" in builder
    assert "pip uninstall --yes pip" in runtime


def test_the_commit_subject_hook_is_installed_and_refuses_a_long_subject() -> (
    None
):
    config = without_comments(
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    hook = config.split("- id: commit-subject", 1)[1].split("- id:", 1)[0]

    assert "scripts/check_commit_subject.py --commit-msg-file" in hook
    assert "stages: [commit-msg]" in hook
    assert violation("fix: " + "x" * (MAX_SUBJECT - 5)) is None
    assert violation("fix: " + "x" * (MAX_SUBJECT - 4)) is not None


def _problems_of_a_step(step: str, root: Path) -> list[str]:
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "a.yml").write_text(
        f"jobs:\n  a:\n    steps:\n      {step}\n", encoding="utf-8"
    )
    return [problem.split(": ", 1)[1] for problem in check(root)]


@pytest.mark.parametrize(
    "step",
    [
        "- run: pipx install poetry",
        "- run: pipx install --python python3.12 poetry",
        "- run: pipx run poetry build",
        "- run: pip install --upgrade 'poetry'",
        "- run: pip install --upgrade pip poetry",
        "- run: curl -sSL https://install.python-poetry.org | python3 -",
        "- uses: snok/install-poetry@v1\n        with:\n          x: true",
    ],
)
def test_a_poetry_installed_with_no_version_is_refused(
    step: str, tmp_path: Path
) -> None:
    assert _problems_of_a_step(step, tmp_path) == [
        "Poetry is installed with no version; read .poetry-version"
    ]


@pytest.mark.parametrize(
    "step",
    [
        "# Not `pipx install poetry`, nor snok/install-poetry.",
        "- run: make build  # with poetry==2.1, or pip install poetry",
        '- run: pipx install "poetry==$(cat .poetry-version)"',
        '- run: pipx run --spec "poetry==$(cat .poetry-version)" poetry build',
        "- run: pip install tox && poetry install",
    ],
)
def test_a_comment_or_a_poetry_at_its_pin_is_accepted(
    step: str, tmp_path: Path
) -> None:
    assert _problems_of_a_step(step, tmp_path) == []


def test_the_project_follows_its_own_version_pins() -> None:
    assert check(REPO_ROOT) == []


@pytest.mark.parametrize(
    ("files", "needle"),
    [
        (
            {"Dockerfile": "FROM python:3.11-slim\n"},
            "contradicts .python-version",
        ),
        (
            {".github/workflows/ci.yml": "        python-version: '3.11'\n"},
            "python-version",
        ),
    ],
)
def test_a_version_that_contradicts_its_pin_is_reported(
    tmp_path: Path, files: dict[str, str], needle: str
) -> None:
    (tmp_path / ".python-version").write_text("3.15\n", encoding="utf-8")
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    problems = check(tmp_path)

    assert any(needle in problem for problem in problems), problems

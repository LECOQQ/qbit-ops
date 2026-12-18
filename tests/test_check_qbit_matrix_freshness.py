"""Unit tests for `scripts/check_qbit_matrix_freshness.py`.

All network access is mocked, so this runs in the ordinary offline
`make check` suite.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import check_qbit_matrix_freshness as freshness
import pytest


def _fake_response(payload: dict) -> FakeHTTPResponse:
    return FakeHTTPResponse(payload)


class FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


def test_fetch_latest_stable_version_parses_the_release_tag() -> None:
    with patch(
        "urllib.request.urlopen",
        return_value=_fake_response({"tag_name": "release-5.2.3"}),
    ):
        assert freshness.fetch_latest_stable_version() == "5.2.3"


def test_fetch_latest_stable_version_raises_on_network_error() -> None:
    import urllib.error

    with patch(
        "urllib.request.urlopen", side_effect=urllib.error.URLError("boom")
    ):
        with pytest.raises(freshness.FreshnessCheckError):
            freshness.fetch_latest_stable_version()


def test_fetch_latest_stable_version_raises_on_missing_tag_name() -> None:
    with patch("urllib.request.urlopen", return_value=_fake_response({})):
        with pytest.raises(freshness.FreshnessCheckError):
            freshness.fetch_latest_stable_version()


def test_fetch_latest_stable_version_raises_on_unparsable_tag() -> None:
    with patch(
        "urllib.request.urlopen",
        return_value=_fake_response({"tag_name": "release-not-a-version"}),
    ):
        with pytest.raises(freshness.FreshnessCheckError):
            freshness.fetch_latest_stable_version()


def test_newest_matrix_version_picks_the_highest_expected_version() -> None:
    assert freshness.newest_matrix_version() == "5.3.1"


def test_main_reports_fresh_when_matrix_matches_latest(capsys) -> None:
    with patch.object(
        freshness, "fetch_latest_stable_version", return_value="5.3.1"
    ):
        exit_code = freshness.main()
    assert exit_code == 0
    assert "FRESH" in capsys.readouterr().out


def test_sabotage_main_reports_stale_when_a_newer_release_exists(
    capsys,
) -> None:
    with patch.object(
        freshness, "fetch_latest_stable_version", return_value="9.9.9"
    ):
        exit_code = freshness.main()
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "STALE" in out
    assert "MATRIX REVIEW REQUIRED" in out
    # Must never claim qbit-ops itself is broken.
    assert "incompatible" not in out.lower() or "does not mean" in out


def test_main_distinguishes_network_failure_from_staleness(capsys) -> None:
    with patch.object(
        freshness,
        "fetch_latest_stable_version",
        side_effect=freshness.FreshnessCheckError("network down"),
    ):
        exit_code = freshness.main()
    out = capsys.readouterr().out
    assert exit_code == 2
    assert "UNKNOWN" in out
    assert "STALE" not in out


def _run_shell_pattern(
    pattern: str, script_exit_code: int
) -> subprocess.CompletedProcess:
    """Run one CI-step shell fragment under `bash -e {0}`, as GitHub
    Actions executes a `run:` block."""
    script = f"""
set -e
fake_check() {{ return {script_exit_code}; }}
{pattern}
echo "STEP_COMPLETED exit_code=$exit_code"
"""
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=10
    )


def test_sabotage_bash_dash_e_swallows_the_bare_exit_code_capture() -> None:
    """Under `bash -e`, a script line that exits non-zero aborts the step
    before `exit_code=$?` ever runs."""
    result = _run_shell_pattern(
        pattern="fake_check\nexit_code=$?", script_exit_code=1
    )
    assert result.returncode == 1
    assert "STEP_COMPLETED" not in result.stdout


def test_corrected_pattern_captures_the_exit_code_under_bash_dash_e() -> None:
    """`|| exit_code=$?` lets `bash -e` continue past a non-zero exit while
    still capturing the real code."""
    stale = _run_shell_pattern(
        pattern="fake_check || exit_code=$?\nexit_code=${exit_code:-0}",
        script_exit_code=1,
    )
    assert stale.returncode == 0
    assert "STEP_COMPLETED exit_code=1" in stale.stdout

    unknown = _run_shell_pattern(
        pattern="fake_check || exit_code=$?\nexit_code=${exit_code:-0}",
        script_exit_code=2,
    )
    assert unknown.returncode == 0
    assert "STEP_COMPLETED exit_code=2" in unknown.stdout

    fresh = _run_shell_pattern(
        pattern="fake_check || exit_code=$?\nexit_code=${exit_code:-0}",
        script_exit_code=0,
    )
    assert fresh.returncode == 0
    assert "STEP_COMPLETED exit_code=0" in fresh.stdout


def test_freshness_check_never_writes_to_the_matrix_manifest(tmp_path) -> None:
    """The checker must never modify the matrix file."""
    from tests.integration._matrix import MATRIX_MANIFEST_PATH

    before = MATRIX_MANIFEST_PATH.read_text(encoding="utf-8")
    with patch.object(
        freshness, "fetch_latest_stable_version", return_value="9.9.9"
    ):
        freshness.main()
    after = MATRIX_MANIFEST_PATH.read_text(encoding="utf-8")
    assert before == after


# --- Review issue (a stale matrix must be visible) --------------------------


class FakeGh:
    """Record `gh` calls and answer the issue listing from `open_issues`."""

    def __init__(self, open_issues: list[dict] | None = None) -> None:
        self.open_issues = open_issues or []
        self.calls: list[list[str]] = []

    def __call__(self, args) -> str:
        self.calls.append(list(args))
        if args[:2] == ["issue", "list"]:
            return json.dumps(self.open_issues)
        return ""

    def writes(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] != ["issue", "list"]]


def test_stale_opens_one_issue_with_the_fixed_title() -> None:
    gh = FakeGh()

    outcome = freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)

    assert outcome == "created"
    (write,) = gh.writes()
    assert write[:4] == [
        "issue",
        "create",
        "--title",
        freshness.STALE_ISSUE_TITLE,
    ]
    body = write[write.index("--body") + 1]
    assert "9.9.9" in body
    assert "5.3.1" in body
    assert "https://run" in body


def test_stale_again_updates_the_open_issue_and_never_duplicates() -> None:
    gh = FakeGh(
        [
            {"number": 12, "title": freshness.STALE_ISSUE_TITLE},
            {"number": 7, "title": "Something unrelated"},
        ]
    )

    outcome = freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)

    assert outcome == "updated"
    (write,) = gh.writes()
    assert write[:3] == ["issue", "edit", "12"]
    assert "9.9.9" in write[write.index("--body") + 1]


def test_a_similar_title_does_not_count_as_the_open_issue() -> None:
    gh = FakeGh(
        [{"number": 3, "title": freshness.STALE_ISSUE_TITLE + " (old)"}]
    )

    assert (
        freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)
        == "created"
    )


def test_main_report_issue_files_it_only_when_stale() -> None:
    gh = FakeGh()
    with (
        patch.object(freshness, "_run_gh", gh),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="9.9.9"
        ),
    ):
        assert freshness.main(["--report-issue"]) == 1
    assert len(gh.writes()) == 1

    gh = FakeGh()
    with (
        patch.object(freshness, "_run_gh", gh),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="5.3.1"
        ),
    ):
        assert freshness.main(["--report-issue"]) == 0
    with (
        patch.object(freshness, "_run_gh", gh),
        patch.object(
            freshness,
            "fetch_latest_stable_version",
            side_effect=freshness.FreshnessCheckError("network down"),
        ),
    ):
        assert freshness.main(["--report-issue"]) == 2
    assert gh.calls == []


def test_main_without_the_flag_never_calls_gh() -> None:
    gh = FakeGh()
    with (
        patch.object(freshness, "_run_gh", gh),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="9.9.9"
        ),
    ):
        assert freshness.main() == 1
    assert gh.calls == []


def test_a_failing_gh_is_reported_as_exit_3_not_stale(capsys) -> None:
    def broken(args) -> str:
        raise subprocess.CalledProcessError(1, ["gh", *args])

    with (
        patch.object(freshness, "_run_gh", broken),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="9.9.9"
        ),
    ):
        assert freshness.main(["--report-issue"]) == 3
    assert "REPORT FAILED" in capsys.readouterr().out


# --- Workflow wiring ---------------------------------------------------------

_WORKFLOW = (
    Path(__file__).resolve().parent.parent
    / ".github"
    / "workflows"
    / "qbittorrent-matrix.yml"
).read_text(encoding="utf-8")


def test_only_the_freshness_job_may_write_issues() -> None:
    assert _WORKFLOW.count("issues: write") == 1
    assert _WORKFLOW.index("issues: write") > _WORKFLOW.index(
        "\n  freshness-check:"
    )
    assert "\npermissions:\n  contents: read\n\njobs:" in _WORKFLOW


def test_the_freshness_step_asks_for_the_issue() -> None:
    assert "check_qbit_matrix_freshness.py --report-issue" in _WORKFLOW


def test_no_expression_is_interpolated_inside_a_run_block() -> None:
    in_run = False
    run_indent = 0
    offenders = []
    for line in _WORKFLOW.splitlines():
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if in_run and stripped and indent <= run_indent:
            in_run = False
        if in_run and "${{" in line:
            offenders.append(line)
        if stripped.startswith("run:"):
            in_run = stripped.rstrip().endswith("|")
            run_indent = indent
            if "${{" in line:
                offenders.append(line)
    assert offenders == []


def test_every_action_is_pinned_by_commit_sha() -> None:
    uses = re.findall(r"uses:\s*(\S+)", _WORKFLOW)
    assert uses
    assert all(re.fullmatch(r".+@[0-9a-f]{40}", ref) for ref in uses), uses

"""Unit tests for `scripts/check_qbit_matrix_freshness.py`.

All network access is mocked, so this runs in the ordinary offline
`make check` suite.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import types
from pathlib import Path
from unittest.mock import patch

import check_qbit_matrix_freshness as freshness
import pytest
import yaml


@pytest.fixture(autouse=True)
def _no_real_process_from_the_script(monkeypatch) -> None:
    """The script under test never starts a real process, `gh` included.

    Only the script's own `subprocess` is replaced: this file's shell
    tests keep the real one. A path that reaches the boundary fails the
    test instead of calling `gh` with whatever credentials the machine has.
    """

    def refuse(*args, **kwargs):
        raise AssertionError(f"the script started a real process: {args!r}")

    monkeypatch.setattr(
        freshness,
        "subprocess",
        types.SimpleNamespace(
            run=refuse,
            SubprocessError=subprocess.SubprocessError,
            CalledProcessError=subprocess.CalledProcessError,
        ),
    )
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN"):
        monkeypatch.delenv(name, raising=False)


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


@pytest.mark.parametrize("tag_name", [42, ["release-5.3.1"], {"a": 1}, True])
def test_fetch_latest_stable_version_raises_on_a_non_string_tag(
    tag_name,
) -> None:
    with patch(
        "urllib.request.urlopen",
        return_value=_fake_response({"tag_name": tag_name}),
    ):
        with pytest.raises(freshness.FreshnessCheckError):
            freshness.fetch_latest_stable_version()


def test_fetch_latest_stable_version_publishes_the_normalized_form() -> None:
    with patch(
        "urllib.request.urlopen",
        return_value=_fake_response({"tag_name": "release-\n\n  9.9.9\n\n"}),
    ):
        assert freshness.fetch_latest_stable_version() == "9.9.9"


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


def _issue(number: int, title: str, login: str = "app/github-actions") -> dict:
    """An issue as `gh issue list --json number,title,author` renders it."""
    return {
        "number": number,
        "title": title,
        "author": {"is_bot": login.startswith("app/"), "login": login},
    }


def test_stale_again_updates_the_open_issue_and_never_duplicates() -> None:
    gh = FakeGh(
        [
            _issue(12, freshness.STALE_ISSUE_TITLE),
            _issue(7, "Something unrelated"),
        ]
    )

    outcome = freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)

    assert outcome == "updated"
    (write,) = gh.writes()
    assert write[:3] == ["issue", "edit", "12"]
    assert "9.9.9" in write[write.index("--body") + 1]


def test_a_similar_title_does_not_count_as_the_open_issue() -> None:
    gh = FakeGh([_issue(3, freshness.STALE_ISSUE_TITLE + " (old)")])

    assert (
        freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)
        == "created"
    )


def test_the_listing_is_narrowed_to_the_bot_and_asks_for_the_author() -> None:
    gh = FakeGh()

    freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)

    (listing,) = [c for c in gh.calls if c[:2] == ["issue", "list"]]
    assert "author:app/github-actions" in listing[listing.index("--search") + 1]
    assert "author" in listing[listing.index("--json") + 1].split(",")


@pytest.mark.parametrize(
    "third_party",
    [
        _issue(5, freshness.STALE_ISSUE_TITLE, login="someone"),
        _issue(5, freshness.STALE_ISSUE_TITLE, login="app/another-app"),
        {"number": 5, "title": freshness.STALE_ISSUE_TITLE},
        {
            "number": 5,
            "title": freshness.STALE_ISSUE_TITLE,
            "author": {"is_bot": False, "login": "app/github-actions"},
        },
    ],
)
def test_an_issue_of_someone_else_with_the_same_title_is_left_alone(
    third_party,
) -> None:
    gh = FakeGh([third_party])

    outcome = freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)

    assert outcome == "created"
    (write,) = gh.writes()
    assert write[:2] == ["issue", "create"]


def test_the_bots_issue_is_updated_beside_a_third_party_one() -> None:
    gh = FakeGh(
        [
            _issue(2, freshness.STALE_ISSUE_TITLE, login="someone"),
            _issue(9, freshness.STALE_ISSUE_TITLE),
        ]
    )

    assert (
        freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)
        == "updated"
    )
    (write,) = gh.writes()
    assert write[:3] == ["issue", "edit", "9"]


def _neighbours(count: int) -> list[dict]:
    """Bot issues whose title only resembles the review issue's."""
    return [
        _issue(n, f"{freshness.STALE_ISSUE_TITLE} ({n})")
        for n in range(1, count + 1)
    ]


def test_a_full_search_without_the_exact_title_creates_nothing(capsys) -> None:
    gh = FakeGh(_neighbours(freshness.LIST_LIMIT))
    with (
        patch.object(freshness, "_run_gh", gh),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="9.9.9"
        ),
    ):
        assert freshness.main(["--report-issue"]) == 3

    assert gh.writes() == []
    out = capsys.readouterr().out
    assert "REPORT FAILED" in out
    assert "past the limit" in out


def test_a_full_search_that_holds_the_exact_title_still_updates() -> None:
    open_issues = _neighbours(freshness.LIST_LIMIT - 1)
    open_issues.append(_issue(500, freshness.STALE_ISSUE_TITLE))
    gh = FakeGh(open_issues)

    assert (
        freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)
        == "updated"
    )
    (write,) = gh.writes()
    assert write[:3] == ["issue", "edit", "500"]


def test_a_search_that_is_not_full_may_create() -> None:
    gh = FakeGh(_neighbours(freshness.LIST_LIMIT - 1))

    assert (
        freshness.report_stale_issue("9.9.9", "5.3.1", "https://run", gh)
        == "created"
    )


def _main_with_listing(answer) -> tuple[int, list[list[str]]]:
    """Run `main --report-issue` on a stale matrix; `answer` is the `gh issue
    list` outcome (a text, or an exception to raise)."""
    writes: list[list[str]] = []

    def gh(args) -> str:
        if args[:2] == ["issue", "list"]:
            if isinstance(answer, Exception):
                raise answer
            return answer
        writes.append(list(args))
        return ""

    with (
        patch.object(freshness, "_run_gh", gh),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="9.9.9"
        ),
    ):
        return freshness.main(["--report-issue"]), writes


@pytest.mark.parametrize(
    "answer",
    [
        "{}",
        '""',
        "0",
        "null",
        "",
        "[1]",
        '[{"title": 17}]',
        '[{"number": 7, "title": 17}]',
        '[{"number": "7", "title": "t"}]',
        '[{"number": true, "title": "t"}]',
        '[{"number": 7, "title": "t", "author": "bot"}]',
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    ],
)
def test_an_answer_that_is_not_a_list_of_issues_writes_nothing(answer) -> None:
    code, writes = _main_with_listing(answer)

    assert code == 3
    assert writes == []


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
        raise subprocess.CalledProcessError(
            1, ["gh", *args], stderr="HTTP 403: Resource not accessible\n"
        )

    with (
        patch.object(freshness, "_run_gh", broken),
        patch.object(
            freshness, "fetch_latest_stable_version", return_value="9.9.9"
        ),
    ):
        assert freshness.main(["--report-issue"]) == 3
    out = capsys.readouterr().out
    assert "REPORT FAILED" in out
    assert "HTTP 403: Resource not accessible" in out


def test_the_isolation_fixture_refuses_the_real_gh_boundary() -> None:
    """Without this guard a path that skips the double would call `gh`."""
    with pytest.raises(AssertionError, match="real process"):
        freshness._run_gh(["issue", "list"])


# --- Workflow wiring ---------------------------------------------------------

_WORKFLOW = (
    Path(__file__).resolve().parent.parent
    / ".github"
    / "workflows"
    / "qbittorrent-matrix.yml"
).read_text(encoding="utf-8")
_FRESHNESS_JOB = "freshness-check"


def _writes_issues(permissions) -> bool:
    return permissions == "write-all" or (
        isinstance(permissions, dict) and permissions.get("issues") == "write"
    )


# What the fake `poetry` writes for the one call the step must make: a marker,
# then each argument on its own line.
_REPORT_CALL = [
    "CALL",
    "ARG run",
    "ARG python3",
    "ARG scripts/check_qbit_matrix_freshness.py",
    "ARG --report-issue",
]
_ABSOLUTE_PATH = re.compile(r"(^|[\s;&|(=`\"'])/[A-Za-z.]")
# The exit code of the script -> the exit code the step must end with.
_STEP_EXIT_CODES = {0: 0, 1: 0, 2: 0, 3: 3, 7: 7}


def _report_step_problems(workflow: dict, tmp_path: Path) -> list[str]:
    """Run the step that calls the check, as Actions does (`bash -e`), with a
    `poetry` that records its arguments and exits with a chosen code."""
    job = workflow["jobs"][_FRESHNESS_JOB]
    steps = [
        step
        for step in job.get("steps", [])
        if "check_qbit_matrix_freshness.py" in str(step.get("run", ""))
    ]
    if len(steps) != 1:
        return [f"no-report-call: {len(steps)} steps run the check"]
    (step,) = steps

    problems = []
    if step.get("if") is not None or job.get("if") is not None:
        problems.append(
            f"step-disabled: step if {step.get('if')!r}, "
            f"job if {job.get('if')!r}"
        )

    run = str(step["run"])
    if _ABSOLUTE_PATH.search(run):
        # A path with a slash is never looked up in the PATH: it would reach
        # a program of the machine the bench does not hold.
        problems.append("absolute-path: the step runs a command by its path")
    if problems:
        # A finding drawn from the text alone is returned before anything
        # runs: a step that is off, or that names a program by its path,
        # must not be executed.
        return problems

    # The bench is closed: bash by its absolute path, an environment built
    # from nothing, a PATH that holds the test folder alone (where only the
    # fake `poetry` is), that folder as the working directory. Any other
    # command is not found, and the handler writes its name down, so that a
    # trailing `|| true` cannot hide it.
    bash = shutil.which("bash")
    assert bash is not None
    fake_poetry = tmp_path / "poetry"
    fake_poetry.write_text(
        f"#!{bash}\n"
        "printf 'CALL\\n' >> \"$FAKE_CALLS\"\n"
        'for argument in "$@"; do printf \'ARG %s\\n\' "$argument" '
        '>> "$FAKE_CALLS"; done\n'
        'exit "$FAKE_EXIT"\n',
        encoding="utf-8",
    )
    fake_poetry.chmod(0o755)
    not_found = (
        "command_not_found_handle() "
        '{ printf \'%s\\n\' "$1" >> "$FAKE_MISSING"; return 127; }\n'
    )
    for script_code, step_code in _STEP_EXIT_CODES.items():
        calls = tmp_path / f"calls-{script_code}"
        missing = tmp_path / f"missing-{script_code}"
        environment = {
            **{key: f"fake-{key}" for key in step.get("env", {})},
            **{
                name: str(tmp_path / name.lower())
                for name in (
                    "GITHUB_OUTPUT",
                    "GITHUB_ENV",
                    "GITHUB_PATH",
                    "GITHUB_STEP_SUMMARY",
                    "GITHUB_WORKSPACE",
                )
            },
            "PATH": str(tmp_path),
            "HOME": str(tmp_path),
            "FAKE_CALLS": str(calls),
            "FAKE_MISSING": str(missing),
            "FAKE_EXIT": str(script_code),
        }
        done = subprocess.run(
            [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c"]
            + [not_found + run],
            env=environment,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=10,
        )
        made = (
            calls.read_text(encoding="utf-8").splitlines()
            if calls.exists()
            else []
        )
        if made != _REPORT_CALL:
            problems.append(f"no-report-call: poetry received {made!r}")
        lost = (
            missing.read_text(encoding="utf-8").split()
            if missing.exists()
            else []
        )
        if lost:
            problems.append(f"command-not-found: {lost!r}")
        if done.returncode != step_code:
            problems.append(
                f"exit-code: the check exiting {script_code} ends the step "
                f"with {done.returncode}, not {step_code}"
            )
    return problems


def _concurrency_group(concurrency) -> str | None:
    if isinstance(concurrency, dict):
        concurrency = concurrency.get("group")
    return concurrency if isinstance(concurrency, str) else None


def _workflow_problems(text: str, tmp_path: Path) -> list[str]:
    """What the parsed workflow gets wrong, one `kind: detail` per problem."""
    workflow = yaml.safe_load(text)
    root = workflow.get("permissions")
    jobs = workflow["jobs"]
    problems = []

    if root != {"contents": "read"}:
        problems.append(f"issues-write: root permissions are {root!r}")
    for name, job in jobs.items():
        effective = job.get("permissions", root)
        if _writes_issues(effective) != (name == _FRESHNESS_JOB):
            problems.append(f"issues-write: {name} has {effective!r}")

    for name, job in jobs.items():
        for step in job.get("steps", []):
            if "${{" in str(step.get("run", "")):
                problems.append(f"expression-in-run: {name}: {step!r}")

    problems.extend(_report_step_problems(workflow, tmp_path))

    concurrency = jobs[_FRESHNESS_JOB].get("concurrency")
    group = concurrency.get("group") if isinstance(concurrency, dict) else None
    if (
        not isinstance(group, str)
        or not group
        or "${{" in group
        or concurrency.get("cancel-in-progress") is not False
    ):
        problems.append(f"concurrency: {concurrency!r}")
    else:
        elsewhere = {
            name: _concurrency_group(node.get("concurrency"))
            for name, node in {"(workflow)": workflow, **jobs}.items()
            if name != _FRESHNESS_JOB
        }
        problems.extend(
            f"concurrency: {name} shares the group {group!r}"
            for name, other in elsewhere.items()
            if other == group
        )

    uses = [
        ref
        for node in (
            *jobs.values(),
            *(s for j in jobs.values() for s in j.get("steps", [])),
        )
        if (ref := node.get("uses"))
    ]
    if not uses:
        problems.append("unpinned: no action found")
    problems.extend(
        f"unpinned: {ref}"
        for ref in uses
        if not re.fullmatch(r".+@[0-9a-f]{40}", ref)
    )
    return problems


def test_the_workflow_keeps_its_guarantees(tmp_path) -> None:
    """Rights, interpolation, the concurrency group and the pins, read from
    the parsed YAML (comments and folding change nothing); and the step that
    reports, run for real: the call it makes and the exit code it ends with."""
    assert _workflow_problems(_WORKFLOW, tmp_path) == []


_RUN_LINE = "check_qbit_matrix_freshness.py --report-issue || exit_code=$?"
_CALL_LINE = "poetry run python3 scripts/" + _RUN_LINE


@pytest.mark.parametrize(
    ("kind", "old", "new"),
    [
        (
            "issues-write",
            "permissions:\n  contents: read\n\njobs:",
            "permissions:\n  contents: read\n  issues: write\n\njobs:",
        ),
        (
            "issues-write",
            "  generate-matrix:\n",
            "  generate-matrix:\n    permissions:\n      issues: write\n",
        ),
        (
            "issues-write",
            "      issues: write\n",
            "      # issues: write\n",
        ),
        (
            "no-report-call",
            _RUN_LINE,
            "check_qbit_matrix_freshness.py || exit_code=$? # --report-issue",
        ),
        (
            "no-report-call",
            "poetry run python3 scripts/check_qbit_matrix_freshness.py",
            "echo poetry run python3 scripts/check_qbit_matrix_freshness.py",
        ),
        (
            "no-report-call",
            _RUN_LINE,
            "check_qbit_matrix_freshness.py || exit_code=$?\n"
            "          echo --report-issue",
        ),
        (
            "no-report-call",
            "python3 scripts/check_qbit_matrix_freshness.py --report-issue",
            "python3 'scripts/check_qbit_matrix_freshness.py --report-issue'",
        ),
        (
            "no-report-call",
            _CALL_LINE,
            f"{_CALL_LINE}\n          {_CALL_LINE}",
        ),
        (
            "command-not-found",
            _CALL_LINE,
            f"gh issue create --title t --body b\n          {_CALL_LINE}",
        ),
        (
            "command-not-found",
            _CALL_LINE,
            f"python3 -c pass\n          {_CALL_LINE}",
        ),
        (
            "command-not-found",
            _CALL_LINE,
            f"gh issue create --title t || true\n          {_CALL_LINE}",
        ),
        (
            "command-not-found",
            _CALL_LINE,
            f"python3 -c pass || true\n          {_CALL_LINE}",
        ),
        (
            "exit-code",
            "--report-issue || exit_code=$?",
            "--report-issue",
        ),
        (
            "step-disabled",
            "        env:\n          GH_TOKEN:",
            "        if: false\n        env:\n          GH_TOKEN:",
        ),
        (
            "step-disabled",
            "    name: Check for a newer stable qBittorrent release\n",
            "    name: Check for a newer stable qBittorrent release\n"
            "    if: false\n",
        ),
        (
            "exit-code",
            "            exit 3\n",
            "            exit 0\n",
        ),
        (
            "concurrency",
            "  generate-matrix:\n",
            "  generate-matrix:\n    concurrency:\n"
            "      group: qbittorrent-matrix-freshness\n"
            "      cancel-in-progress: false\n",
        ),
        (
            "expression-in-run",
            "          exit_code=${exit_code:-0}\n",
            '          echo "${{ github.run_id }}"\n',
        ),
        (
            "expression-in-run",
            "          exit_code=${exit_code:-0}\n",
            "          echo >\n          ${{ github.run_id }}\n",
        ),
        (
            "concurrency",
            "      cancel-in-progress: false\n",
            "      cancel-in-progress: true\n",
        ),
        (
            "concurrency",
            "      group: qbittorrent-matrix-freshness\n",
            "      group: ${{ github.run_id }}\n",
        ),
        (
            "unpinned",
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "actions/checkout@v7",
        ),
    ],
)
def test_each_way_to_break_the_workflow_is_caught(
    kind, old, new, tmp_path
) -> None:
    assert old in _WORKFLOW, "the mutation no longer applies to the workflow"
    mutated = _WORKFLOW.replace(old, new, 1)

    assert any(
        problem.startswith(f"{kind}:")
        for problem in _workflow_problems(mutated, tmp_path)
    )


def test_a_command_run_by_its_path_is_caught_and_never_launched(
    tmp_path,
) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    marker = tmp_path / "witness-launched"
    witness = tmp_path / "witness" / "gh"
    witness.parent.mkdir()
    witness.write_text(f"#!{bash}\n: > {marker}\n", encoding="utf-8")
    witness.chmod(0o755)
    mutated = _WORKFLOW.replace(
        _CALL_LINE, f"{witness} issue create || true\n          {_CALL_LINE}", 1
    )
    assert mutated != _WORKFLOW

    problems = _workflow_problems(mutated, tmp_path)

    assert any(problem.startswith("absolute-path:") for problem in problems)
    assert not marker.exists(), "the step was run: the witness was launched"

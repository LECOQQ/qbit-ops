"""Check whether a newer stable qBittorrent release exists than the newest
entry in the packaged compatibility manifest
(`qbit_core.qbit.compatibility`, `qbit_core/data/qbittorrent-matrix.toml`).

This is a **detector, not an updater**: it never edits the matrix, never
marks a new release as supported, and never runs as part of ordinary
offline `make check` (no network access there). It is meant to be run
manually or as an extra step in the scheduled
`.github/workflows/qbittorrent-matrix.yml` workflow.

Exit codes:
    0  fresh      -- the matrix's newest entry is the latest known stable
                     release, or newer (should not happen, but is not an
                     error either).
    1  stale      -- a newer stable release was found. This means "matrix
                     review required", not "qbit-ops is incompatible" --
                     nothing about qbit-ops's behavior has been disproven.
    2  unknown     -- the authoritative source could not be reached or
                     parsed. Distinguished from `stale` on purpose: a
                     network failure must never be reported as staleness.
    3  report      -- `--report-issue` found the matrix stale but could not
                     open or update the review issue (including when the
                     search is full and cannot tell whether it is open).

With `--report-issue`, a `stale` result also opens the review issue (fixed
title), or refreshes the one already open -- never a second one -- through
the `gh` CLI, which reads its token and repository from `GH_TOKEN` and
`GH_REPO`. Only issues the Actions bot opened count: one of a third party
with the same title is left alone. `unknown` never touches an issue.

Reading the latest release uses the public, unauthenticated GitHub releases
API for `qbittorrent/qBittorrent` -- no token or repository secret required.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence

from packaging.version import InvalidVersion, Version

from qbit_core.qbit.compatibility import (
    CompatibilityManifestError,
    load_compatibility_evidence,
)

RELEASES_API_URL = (
    "https://api.github.com/repos/qbittorrent/qBittorrent/releases/latest"
)
REQUEST_TIMEOUT_SECONDS = 10
STALE_ISSUE_TITLE = "qBittorrent matrix review required"
# How `gh` names the author of an issue opened with the workflow token. The
# `--app` flag is not used: gh 2.108 returned no issue for a repository that
# has bot issues, where the search qualifier below finds them.
BOT_LOGIN = "app/github-actions"
GH_TIMEOUT_SECONDS = 60
LIST_LIMIT = 100

GhRunner = Callable[[Sequence[str]], str]


class FreshnessCheckError(RuntimeError):
    """Report that the authoritative source could not be reached or parsed."""


class ReportError(RuntimeError):
    """The review issue cannot be told apart from what `gh` answered."""


def fetch_latest_stable_version(url: str = RELEASES_API_URL) -> str:
    """Return the latest non-prerelease qBittorrent version, e.g. "5.2.3".

    Raises `FreshnessCheckError` on any network or parsing failure --
    callers must treat that as "unknown", never as "no newer release".
    """
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "qbit-ops-freshness-check",
        },
    )
    try:
        # `url` is a fixed https GitHub API endpoint.
        # nosemgrep: dynamic-urllib-use-detected
        with urllib.request.urlopen(
            request, timeout=REQUEST_TIMEOUT_SECONDS
        ) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise FreshnessCheckError(f"could not reach {url}: {error}") from error
    except json.JSONDecodeError as error:
        raise FreshnessCheckError(
            f"could not parse response from {url}: {error}"
        ) from error

    tag_name = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag_name, str) or not tag_name:
        raise FreshnessCheckError(
            f"no 'tag_name' string in response from {url}: {payload!r}"
        )

    # qbittorrent/qBittorrent tags releases as "release-X.Y.Z".
    version_text = tag_name.removeprefix("release-")
    try:
        # The normalized form is what reaches the issue text: surrounding
        # blanks or lines the parser tolerates never do.
        return str(Version(version_text))
    except InvalidVersion as error:
        raise FreshnessCheckError(
            f"tag_name {tag_name!r} does not parse as a version: {error}"
        ) from error


def newest_matrix_version() -> str:
    """Return the highest `expected_version` across every matrix entry."""
    try:
        evidence = load_compatibility_evidence()
    except CompatibilityManifestError as error:
        raise FreshnessCheckError(
            f"could not read the packaged compatibility manifest: {error}"
        ) from error

    return evidence.latest().expected_version.removeprefix("v")


def _run_gh(args: Sequence[str]) -> str:
    return subprocess.run(
        ["gh", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT_SECONDS,
    ).stdout


def _is_well_formed(issue: object) -> bool:
    """An issue as asked of `gh`: an integer number, a text title, an author
    that is an object (or null, or absent)."""
    return (
        isinstance(issue, dict)
        and isinstance(issue.get("number"), int)
        and not isinstance(issue["number"], bool)
        and isinstance(issue.get("title"), str)
        and isinstance(issue.get("author"), dict | None)
    )


def _is_bot_issue(issue: dict) -> bool:
    """True when `gh issue list --json author` says the Actions bot opened it.

    `gh` renders that author as
    `{"is_bot": true, "login": "app/github-actions"}`.
    """
    author = issue.get("author")
    return (
        isinstance(author, dict)
        and author.get("is_bot") is True
        and author.get("login") == BOT_LOGIN
    )


def report_stale_issue(
    latest_stable: str,
    matrix_version: str,
    run_url: str,
    run_gh: GhRunner | None = None,
) -> str:
    """Open the review issue, or refresh the one already open.

    The title is fixed, so a second stale week updates the same issue
    instead of adding another. Only issues opened by the Actions bot are
    looked at: an issue of a third party with the same title is neither
    read nor edited, and the search is narrowed to the bot so the listing
    limit rarely hides the open issue. When the search is full and none of
    its results has the exact title, the open issue may be past the limit:
    nothing is created and `ReportError` is raised. Returns `"created"` or
    `"updated"`.
    """
    run_gh = run_gh or _run_gh
    body = (
        f"qBittorrent {latest_stable} is available; the newest matrix entry "
        f"is {matrix_version}.\n\n"
        "This is a review request, not evidence that qbit-ops is "
        "incompatible: the release has not yet been container-integration "
        "tested. The pull request that adds it to the matrix closes this "
        "issue.\n\n"
        f"Latest check: {run_url}"
    )
    listing = json.loads(
        run_gh(
            [
                "issue",
                "list",
                "--state",
                "open",
                "--search",
                f'author:{BOT_LOGIN} "{STALE_ISSUE_TITLE}" in:title',
                "--json",
                "number,title,author",
                "--limit",
                str(LIST_LIMIT),
            ]
        )
    )
    if not isinstance(listing, list) or not all(
        _is_well_formed(issue) for issue in listing
    ):
        raise ReportError(
            "gh did not answer a list of issues (number, title, author)"
        )
    open_numbers = sorted(
        issue["number"]
        for issue in listing
        if issue["title"] == STALE_ISSUE_TITLE and _is_bot_issue(issue)
    )
    if open_numbers:
        run_gh(["issue", "edit", str(open_numbers[0]), "--body", body])
        return "updated"
    if len(listing) >= LIST_LIMIT:
        raise ReportError(
            f"the search returned {LIST_LIMIT} issues, the most it is asked "
            "for, and none has the exact title: the open issue may be past "
            "the limit, so none is created"
        )
    run_gh(["issue", "create", "--title", STALE_ISSUE_TITLE, "--body", body])
    return "created"


def main(argv: Sequence[str] = ()) -> int:
    parser = argparse.ArgumentParser(
        description="Check the compatibility matrix against the latest release."
    )
    parser.add_argument(
        "--report-issue",
        action="store_true",
        help="when stale, open or refresh the review issue (needs gh)",
    )
    args = parser.parse_args(argv)

    try:
        matrix_version = newest_matrix_version()
    except FreshnessCheckError as error:
        print(f"UNKNOWN: could not read the matrix manifest: {error}")
        return 2

    try:
        latest_stable = fetch_latest_stable_version()
    except FreshnessCheckError as error:
        print(
            f"UNKNOWN: could not determine the latest stable release: {error}"
        )
        print("This is a network/source failure, not evidence of staleness.")
        return 2

    if Version(latest_stable) > Version(matrix_version):
        print(
            f"STALE: qBittorrent {latest_stable} is available; the newest "
            f"matrix entry is {matrix_version}. MATRIX REVIEW REQUIRED -- "
            "this does not mean qbit-ops is incompatible with "
            f"{latest_stable}, only that it has not yet been "
            "container-integration tested against it. The packaged "
            "compatibility manifest (qbit_core/data/qbittorrent-matrix.toml) "
            "was not modified by this check."
        )
        if args.report_issue:
            try:
                outcome = report_stale_issue(
                    latest_stable,
                    matrix_version,
                    os.environ.get("RUN_URL", "(run link unavailable)"),
                )
            except (
                OSError,
                subprocess.SubprocessError,
                json.JSONDecodeError,
                UnicodeDecodeError,
                ReportError,
                KeyError,
                TypeError,
            ) as error:
                stderr = getattr(error, "stderr", None)
                detail = (
                    f" -- gh said: {stderr.strip()[:500]}"
                    if isinstance(stderr, str) and stderr.strip()
                    else ""
                )
                print(
                    f"REPORT FAILED: could not update the issue: {error}"
                    f"{detail}"
                )
                return 3
            print(f"Review issue {outcome}.")
        return 1

    print(
        f"FRESH: matrix newest entry ({matrix_version}) is the latest "
        "stable release."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

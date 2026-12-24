#!/usr/bin/env python3
"""Point a Homebrew formula at a newly published PyPI sdist.

Run after the release is live on PyPI, never before: the formula pins a
SHA-256, and that hash does not exist until the artifact has been built
and uploaded. A release-please PR is written before the tag, so it
cannot carry this value -- the file it would hash has not been made yet.

    release PR -> merge -> tag -> publish.yml -> sdist on PyPI
                                                  ^ the hash exists here

Rewrites exactly two lines: the formula's own `url` and `sha256`. The
`resource` blocks are left alone -- they pin the dependency closure, and
regenerating those is `brew update-python-resources`, which needs
Homebrew itself and runs as the next step of the workflow.

Idempotent: a formula already pointing at the requested artifact is left
untouched and reported as such, so a re-run cannot produce an empty
commit. A formula already past the requested release is left alone too:
re-running an old release never takes the tap back.

With `--dist`, first fails unless PyPI serves exactly the files of that
folder, names and digests: an upload skips a file PyPI already has. Files
that are only not listed yet exit 75, as PyPI may show them later.

With `--rendered`, fails unless that file is the formula moved to the
release, its `resource` blocks aside, then writes into the formula the very
bytes it judged: the workflow asks this of the file its token-less job hands
over, before pushing it. A formula already past the release is left alone
and the file is not read.

With `--max-lag-hours`, writes nothing and fails when a release newer than
the formula has been on PyPI for longer than that.

Exit status: 0 done, 1 refused, 2 bad arguments, 3 the formula is behind,
75 PyPI does not list the release, or all its files, yet -- the only
outcome worth retrying.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from typing import Any

PYPI_JSON = "https://pypi.org/pypi/{package}/{version}/json"
PYPI_PROJECT_JSON = "https://pypi.org/pypi/{package}/json"
# Releases only: a pre-release or a post-release never reaches the tap.
RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")

EXIT_REFUSED = 1
EXIT_BEHIND = 3
EXIT_NOT_LISTED = 75  # EX_TEMPFAIL

# The formula's own url/sha are the ones before the first `resource`
# block. Anchored on that boundary rather than on "the first match":
# both read the same today, and only this one keeps reading correctly if
# a future formula grows a `head` or `bottle` stanza above them.
RESOURCE_START = re.compile(r"^\s*resource\s+\"", re.MULTILINE)
URL_LINE = re.compile(r'^(?P<indent>\s*)url\s+"(?P<value>[^"]*)"', re.MULTILINE)
SHA_LINE = re.compile(
    r'^(?P<indent>\s*)sha256\s+"(?P<value>[^"]*)"', re.MULTILINE
)

# Where PyPI serves its files, and the digest it gives each one.
FILES_URL = r"https://files\.pythonhosted\.org/packages/(?:[A-Za-z0-9._+-]+/)*"
SHA256 = r"[0-9a-f]{64}"
# A `resource` block in the one form `brew update-python-resources` writes,
# with the blank line after it.
RESOURCE = (
    r' {2}resource "(?P<name>[A-Za-z0-9._-]+)" do\n'
    rf' {{4}}url "{FILES_URL}(?P<file>[A-Za-z0-9._+-]+)"\n'
    rf' {{4}}sha256 "{SHA256}"\n'
    r" {2}end\n\n?"
)
ONE_RESOURCE = re.compile(rf"^{RESOURCE}", re.MULTILINE)
RESOURCE_RUN = re.compile(rf"^(?:{RESOURCE})+", re.MULTILINE)


class BumpError(RuntimeError):
    """A refusal that names what to do about it."""


class NotListedYet(BumpError):
    """PyPI does not list what is expected yet; a later call may."""


def read_pypi(endpoint: str) -> dict[str, Any]:
    """The JSON document of a PyPI endpoint."""
    try:
        # `endpoint` is a fixed https PyPI URL template.
        # nosemgrep: dynamic-urllib-use-detected
        with urllib.request.urlopen(endpoint, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise NotListedYet(
                f"PyPI does not list {endpoint}. Publish the release before "
                "bumping the tap: the hash does not exist until then."
            ) from error
        raise BumpError(f"PyPI returned {error.code} for {endpoint}") from error
    except (OSError, http.client.HTTPException) as error:
        raise BumpError(f"Could not reach PyPI: {error}") from error
    except ValueError as error:
        raise BumpError(f"PyPI sent no JSON for {endpoint}") from error
    if not isinstance(payload, dict):
        raise BumpError(f"PyPI sent no JSON object for {endpoint}")
    return payload


def resolve_sdist(package: str, version: str) -> tuple[str, str]:
    """The `(url, sha256)` of one release's source distribution.

    Reads PyPI rather than recomputing locally: the URL path is derived
    from a digest PyPI itself assigns, so it cannot be constructed from
    the file. Wheels are ignored -- Homebrew builds from source. Both
    values are written into Ruby, so each must have the exact form PyPI
    gives it, and a yanked sdist is refused.
    """
    payload = read_pypi(PYPI_JSON.format(package=package, version=version))
    name = f"{package.replace('-', '_')}-{version}.tar.gz"

    try:
        for entry in payload.get("urls", []):
            if entry.get("packagetype") != "sdist":
                continue
            if entry.get("yanked"):
                raise BumpError(
                    f"{package} {version} was yanked from PyPI: the formula "
                    "does not move to it."
                )
            url, sha256 = entry["url"], entry["digests"]["sha256"]
            if not re.fullmatch(FILES_URL + re.escape(name), url):
                raise BumpError(
                    f"PyPI gives {url!r} for the sdist of {package} "
                    f"{version}, not {name} on its file host."
                )
            if not re.fullmatch(SHA256, sha256):
                raise BumpError(
                    f"PyPI gives {sha256!r} as the SHA-256 of {name}."
                )
            return url, sha256
    except (AttributeError, KeyError, TypeError) as error:
        raise BumpError(
            f"PyPI's listing of {package} {version} has an unexpected shape."
        ) from error

    raise BumpError(
        f"{package} {version} has no source distribution on PyPI. A "
        "Homebrew formula builds from source and cannot use a wheel."
    )


def check_dist(folder: Path, package: str, version: str) -> None:
    """Refuse unless PyPI serves exactly the files of `folder`."""
    payload = read_pypi(PYPI_JSON.format(package=package, version=version))
    try:
        entries = [
            (entry["filename"], entry["digests"]["sha256"])
            for entry in payload["urls"]
        ]
        listed = dict(entries)
    except (KeyError, TypeError) as error:
        raise BumpError(
            f"PyPI's listing of {package} {version} has an unexpected shape."
        ) from error
    if len(listed) != len(entries):
        raise BumpError(f"PyPI lists a file of {package} {version} twice.")
    built = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.iterdir()
    }
    unlisted = [
        f"{name} is built but not on PyPI"
        for name in sorted(built.keys() - listed.keys())
    ]
    gaps = [
        f"{name} is on PyPI but not built"
        for name in sorted(listed.keys() - built.keys())
    ]
    gaps += [
        f"{name} on PyPI is not the file built"
        for name in sorted(built.keys() & listed.keys())
        if built[name] != listed[name]
    ]
    if gaps or unlisted:
        # A file still missing may show up; a wrong one never goes away.
        refusal = BumpError if gaps else NotListedYet
        raise refusal(
            f"PyPI and the build disagree on {package} {version}: "
            f"{'; '.join(unlisted + gaps)}."
        )


def _split_head(text: str) -> tuple[str, str]:
    """`(before the first resource block, the rest)`."""
    match = RESOURCE_START.search(text)
    if match is None:
        return text, ""
    return text[: match.start()], text[match.start() :]


def _release(version: str) -> tuple[int, ...]:
    """A release number, comparable. Refuses any other form."""
    if not RELEASE.fullmatch(version):
        raise BumpError(f"{version!r} is not a release number (X.Y.Z).")
    return tuple(int(part) for part in version.split("."))


def formula_version(text: str, package: str) -> str:
    """The release the formula's own `url` points at."""
    head, _ = _split_head(text)
    url = URL_LINE.search(head)
    archive = rf"/{re.escape(package.replace('-', '_'))}-([0-9.]+)\.tar\.gz$"
    found = re.search(archive, url["value"]) if url else None
    if found is None:
        raise BumpError(
            "The formula's `url` names no release of the package. The "
            "formula's shape changed -- update this script."
        )
    return found[1]


def overdue_release(
    releases: dict[str, Any],
    current: str,
    *,
    now: datetime,
    max_lag: timedelta,
) -> str | None:
    """The oldest release past `current` whose sdist is older than `max_lag`."""
    reached = _release(current)
    overdue: list[tuple[tuple[int, ...], str]] = []
    try:
        for version, files in releases.items():
            if not RELEASE.fullmatch(version) or _release(version) <= reached:
                continue
            if any(
                entry["packagetype"] == "sdist"
                and not entry["yanked"]
                and now - datetime.fromisoformat(entry["upload_time_iso_8601"])
                > max_lag
                for entry in files
            ):
                overdue.append((_release(version), version))
    except (KeyError, TypeError, ValueError) as error:
        raise BumpError(
            "PyPI's list of releases has an unexpected shape."
        ) from error
    return min(overdue)[1] if overdue else None


def check_lag(formula: Path, package: str, hours: int) -> int:
    """Report whether the formula trails PyPI by more than `hours`."""
    current = formula_version(formula.read_text(encoding="utf-8"), package)
    payload = read_pypi(PYPI_PROJECT_JSON.format(package=package))
    releases = payload.get("releases")
    if not isinstance(releases, dict):
        raise BumpError("PyPI's answer carries no list of releases.")
    late = overdue_release(
        releases, current, now=datetime.now(UTC), max_lag=timedelta(hours=hours)
    )
    if late is None:
        print(f"The formula ({current}) is not behind PyPI by {hours} hours.")
        return 0
    print(
        f"ERROR: the formula is at {current}, and {package} {late} has been "
        f"on PyPI for more than {hours} hours.",
        file=sys.stderr,
    )
    return EXIT_BEHIND


def bump(text: str, *, url: str, sha256: str) -> tuple[str, bool]:
    """Rewrite the formula head. Returns the text and whether it changed."""
    head, tail = _split_head(text)

    url_match = URL_LINE.search(head)
    sha_match = SHA_LINE.search(head)
    if url_match is None or sha_match is None:
        raise BumpError(
            "No top-level `url`/`sha256` found before the first `resource` "
            "block. The formula's shape changed -- update this script "
            "rather than letting it edit the wrong line."
        )

    if url_match.group("value") == url and sha_match.group("value") == sha256:
        return text, False

    head = URL_LINE.sub(
        lambda m: f'{m.group("indent")}url "{url}"', head, count=1
    )
    head = SHA_LINE.sub(
        lambda m: f'{m.group("indent")}sha256 "{sha256}"', head, count=1
    )
    return head + tail, True


def _canonical(name: str) -> str:
    """A package name as PyPI compares it."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _outside_resources(text: str) -> list[str]:
    """The parts of a formula that no run of resource blocks covers."""
    parts, end = [], 0
    for run in RESOURCE_RUN.finditer(text):
        parts.append(text[end : run.start()])
        end = run.end()
    return [*parts, text[end:]]


def check_rendered(expected: str, rendered: str) -> None:
    """Refuse a formula differing from `expected` by more than resources."""
    for block in ONE_RESOURCE.finditer(rendered):
        own = re.escape(_canonical(block["name"])) + "-[0-9]"
        if not re.match(own, _canonical(block["file"])):
            raise BumpError(
                f"The resource {block['name']} fetches {block['file']}, the "
                "file of another name."
            )
    wanted = _outside_resources(expected)
    found = _outside_resources(rendered)
    if wanted != found:
        lines = zip_longest(
            "".join(wanted).split("\n"), "".join(found).split("\n")
        )
        line = next((got for want, got in lines if want != got), "resource")
        raise BumpError(
            "The rendered formula differs outside its resources, first at "
            f"{line!r}. The tap's main may also have moved since the formula "
            "was written: if so, dispatch again from the tag."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("formula", type=Path, help="path to the .rb formula")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--version", help="release version")
    action.add_argument(
        "--max-lag-hours",
        type=int,
        help="fail when a newer release has been on PyPI for longer",
    )
    parser.add_argument("--package", default="qbit-ops")
    parser.add_argument(
        "--rendered", type=Path, help="write this formula, once judged"
    )
    parser.add_argument(
        "--dist",
        type=Path,
        help="fail unless PyPI serves the files of this folder",
    )
    parser.add_argument("--url", help="skip the PyPI lookup (testing)")
    parser.add_argument("--sha256", help="skip the PyPI lookup (testing)")
    parser.add_argument(
        "--check",
        action="store_true",
        help="report whether a bump is needed without writing",
    )
    args = parser.parse_args(argv)

    if bool(args.url) != bool(args.sha256):
        parser.error("--url and --sha256 go together, or neither.")

    try:
        if args.max_lag_hours is not None:
            return check_lag(args.formula, args.package, args.max_lag_hours)

        version = args.version.removeprefix("v")
        requested = _release(version)
        if args.dist:
            check_dist(args.dist, args.package, version)
        original = args.formula.read_text(encoding="utf-8")
        current = formula_version(original, args.package)
        if _release(current) > requested:
            print(
                f"The formula is already at {current}, newer than {version}; "
                "nothing to write."
            )
            return 0

        if args.url:
            url, sha256 = args.url, args.sha256
        else:
            url, sha256 = resolve_sdist(args.package, version)

        updated, changed = bump(original, url=url, sha256=sha256)
        if args.rendered:
            # Byte for byte: Ruby does not read newlines as Python does.
            judged = args.rendered.read_bytes()
            check_rendered(updated, judged.decode("utf-8"))
            if not args.check:
                args.formula.write_bytes(judged)
            print(f"{args.rendered} moves the release and resources only.")
            return 0
    except NotListedYet as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return EXIT_NOT_LISTED
    except (BumpError, OSError, UnicodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return EXIT_REFUSED

    if not changed:
        print(f"Already at {args.package} {version}; nothing to write.")
        return 0

    if args.check:
        print(f"Would bump to {args.package} {version}.")
        return 0

    args.formula.write_text(updated, encoding="utf-8")
    print(f"Bumped {args.formula} to {args.package} {version}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

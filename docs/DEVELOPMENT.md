---
title: "Contributor workflow"
description: "Development setup, test tiers, and release validation -- the operational reference for contributors"
status: stable
---

# 🛠️ Contributor workflow

## Setup

```bash
git clone https://github.com/LECOQQ/qbit-ops.git
cd qbit-ops
make install
```

Installs dependencies and the Git hooks listed in
`.pre-commit-config.yaml`: AI hygiene before each commit, then the
Conventional Commits, provenance and body checks on its message, and a
pre-push hook. The `agent-harness` checks run only where that command is
installed; elsewhere they pass.

## Test tiers

### 1. Focused edit-loop tests

While iterating on one module, run only the tests that exercise it:

```bash
poetry run pytest tests/test_doctor.py -k compatibility
```

**Isolation rule (mandatory)**: a test or smoke script must never be
able to discover a real `.env` or `~/.config/qbit-ops/.env` (resolved
by `qbit_ops.config._get_default_env_files()`). Run with a temporary
`HOME`/`XDG_CONFIG_HOME` and an isolated working directory, or set fake
`QBIT_HOST`/`QBIT_USER`/`QBIT_PASSWORD` values first -- never assume an
absent `.env` in the cwd is enough.

### 2. `make check-fast` -- fast local checkpoint

```bash
make check-fast
```

The same gates as `make check` -- Ruff, `black --check` (`make
format-check`), Pyright (`make typecheck`), ShellCheck, version-sync,
tool-version pins, documentation-link consistency, AI-hygiene rules --
then every hermetic non-Docker, non-TUI test. No network access. Use
while iterating -- **not a substitute for `make check`** before a push. It
ends by naming what it did not run.

`check-fast` uses one Python. The image and CI also run the newest one,
named in `.python-version`, and the standard library differs between the
two:

```bash
make test-newest-python                            # test files changed since origin/main
make test-newest-python TESTS="tests/test_x.py"    # or the ones you name
```

The target picks changed test files, not the tests of the code you changed:
with no test file touched it runs nothing and says so. Each run rebuilds its
own virtualenv in `.venv-newest/` with the interpreter asked for and installs
the locked dependencies there, from the Poetry cache when it holds them and
from the network otherwise. Your usual environment is left alone. The target
downloads no interpreter: install that Python yourself, or point
`PYTHON_NEWEST` at one.

### 3. `make test-tui` -- complete TUI suite

```bash
make test-tui
```

The Pilot-based interface tests, mutation lifecycle, concurrency, and
the security/layering guard. Never contacts qBittorrent or Docker.
The slowest block -- covers concurrent-mutation and
race-condition regressions `check-fast` skips for speed.

### 4. `make check` -- the required push/PR gate

```bash
make check
```

The same gates as `make check-fast`, then every hermetic test and the
complete TUI suite. Never touches Docker. This is exactly what CI runs on
every push and pull request -- run it before you push. `make ci` adds the
install and the CLI entrypoint; CI plays it in three jobs side by side, the
gates (`make ci-gates`) and each half of the tests (`make ci-tests
TEST_SLICE=1/2`, then `2/2`).

CI also has a Windows job, on the oldest supported Python: the gates of
`make check-fast` except ShellCheck and the agent checks, with the types of
`tests/` left to Linux, then a written list of tests and `qbit-ops --help`.
The rest of the suite has not been tried on Windows yet. The list is in `ci.yml`: a new test file runs on Windows only once
it is added there.

The hermetic suites run in parallel (`pytest -n auto`). The Docker
targets below deliberately do not: they drive one shared disposable
container, so concurrent workers would collide on its ports and
mutate its state underneath each other.

### 5. Docker-based qBittorrent compatibility tests

Opt-in, local or scheduled-CI only -- never part of `make check` or PR
CI:

```bash
make test-docker QBIT_MATRIX_ID=<id>  # one exact version
make test-docker                       # the full historical matrix
```

`make test-qbit-version` and `make test-qbit-matrix` remain as aliases of
`make test-docker`. Requires Docker: `make doctor` only reports it as
optional, while `make test-docker` and `make demo-up` stop when it is
missing. Starts a disposable container per entry (dedicated
network, loopback-only published port) and runs read-only, mutation,
and tracker-mutation scenarios against it. None of them read your real
`.env` or contact a real qBittorrent instance.

### 6. Fixture capture

```bash
make capture-qbit-fixtures QBIT_MATRIX_ID=<id>
```

The only command that writes to
`tests/compatibility/fixtures/captured-container/<id>/`. Review the
diff before committing.

### 7. `make clean`

Removes locally generated, reproducible artifacts. Safe and idempotent
-- never touches `.venv`, `.git`, `.env`, or committed fixtures.

### 8. Dependency and image maintenance

Not part of `make check`:

```bash
make deps-outdated      # updates the declared ranges allow, lock untouched
make deps-outdated-all  # every outdated top-level dependency, majors included
make deps-update        # `poetry update` within the ranges, then `make check`
make deps-audit         # known vulnerabilities in poetry.lock (alias of `make vulns`, needs network)
make image-scan         # build the image, lint the Dockerfile, report HIGH/CRITICAL CVEs
make arch-check         # the architecture-contract tests only
```

`make image-scan` fails on a hadolint finding; the Trivy report never
fails it.

## Feature worktrees

An isolated branch, worktree and virtualenv for one feature:

```bash
make worktree-new FEATURE=search-regex
make worktree-clean FEATURE=search-regex
```

`worktree-new` symlinks any locally present, gitignored configuration
into the new worktree, but only after Git confirms each target is
ignored -- a tracked file is never replaced by a symlink. The worktree gets its own
`poetry install`: it must never share the main `.venv`, whose editable
install points at the main checkout's `src/`.

### Why the environment is verified, not assumed

Poetry honours an inherited `VIRTUAL_ENV` **ahead of** its own
`virtualenvs.in-project` setting. Run `poetry install` from a worktree
with any environment activated and it reinstalls the project into *that*
environment, pointed at the worktree's `src/` -- so both checkouts then
exercise the wrong code, with no import error and no failing test.

`worktree-new` strips those variables before calling Poetry and then
proves the result, so the failure cannot reach you silently. Check any
checkout at any time:

```bash
make env-attest
```

It reports the expected root, interpreter, virtualenv, the `qbit_core`
and `qbit_ops` files actually imported, and the branch and SHA; it exits
`1` when the virtualenv or either package resolves outside the expected
root. The interpreter is reported but never judged -- a virtualenv
symlinks its `python` to the system binary, so `sys.executable` points
outside the checkout on a perfectly isolated environment.

Running Poetry by hand from a worktree gets none of this. Prefix it:

```bash
env -u VIRTUAL_ENV poetry install --extras tui
```

Editors inherit the same variable. A language server started from a
shell with the main `.venv` activated type-checks a worktree's files
against the *main* checkout's modules and reports errors that do not
exist -- point it at the worktree's own `.venv`, or ignore diagnostics
under `.worktrees/`.

`worktree-clean` is deliberately conservative. It refuses when the
worktree holds uncommitted or untracked work, when the branch is not
integrated, and when the directory is not a registered Git worktree.
A branch counts as integrated when it is an ancestor of the base (merge
commit), when its tree equals the base's (squash), or when every one of
its commits has a patch-equivalent in the base (rebase merge). One
commit missing from the base refuses. It never runs
`git worktree remove --force`. Use `--keep-branch` (via
`python3 scripts/worktree_clean.py`) to drop only the worktree.

## Documentation consistency

```bash
make check-docs
```

Fails on a Markdown link whose local target does not resolve, and on a
backtick-quoted path anchored at a repository root directory
(`docs/...`, `src/...`, `tests/...`) that does not exist. Contextual
shorthand like `shared/selection.py` is deliberately not checked: it
names a real file without naming a path from the repository root. Mark
a deliberate exception with `<!-- doc-links: ignore-next-line -->` on
the preceding line.

## Project site

```bash
make site        # build it into site/, failing on a broken link
make site-serve  # read it on localhost:8000, reloaded on every change
```

<https://lecoqq.github.io/qbit-ops/> is `docs/`, rendered by Zensical from
`zensical.toml`, `overrides/` and `docs/stylesheets/site.css`; its look is
in `docs/DESIGN.md`. A pull request builds it, and a merge to `main` that
touches it publishes it (`.github/workflows/site.yml`). A recipe exists in
English and in French: `tests/test_site_pages.py` and
`tests/test_recipe_commands.py` keep the two alike, and every command valid.

## Seeing the TUI

```bash
python3 scripts/tui_gallery.py                 # -> tmp/design/svg/
python3 scripts/tui_gallery.py --out tmp/design/before/svg
python3 scripts/tui_gallery.py --only filters,sort
```

Drives the real app headlessly and exports each screen as SVG, using
Textual's own `export_screenshot`. A redesign judged from source is
judged on intent; this shows what a terminal would actually paint --
colours, borders, spacing, alignment.

Capture a `before/` directory, make the change, capture an `after/`,
and compare by file name.

**Not a gate.** It has no baseline and fails nothing: during a redesign
every screen changes on purpose, and a wall there would only be
climbed.

What *is* a gate is that the gallery captures the screen it claims to.
A modal that fails to open still exports a valid picture -- of the
screen underneath -- so `tests/test_tui_gallery.py` pins each entry to
text no other screen renders. Those markers are derived by measuring
each screen's exclusive vocabulary, never chosen by eye: a word that
also appears in a table column or a footer binding keeps the test green
on a capture of the wrong screen.

### Measuring the layout

```bash
python3 scripts/tui_wireframe.py --only filters
python3 scripts/tui_wireframe.py --out tmp/design/before/wireframes
python3 scripts/tui_wireframe.py --size 100x30   # fits a narrow editor
```

Draws each screen's widget tree as a true-scale box diagram, from the
regions computed by a real headless layout pass. A terminal is a
character grid, so the wireframe is a projection of the interface at
1:1, not an approximation of it -- which is what lets a hand-edited
wireframe serve as a specification of layout, and lets the built result
be read back against it.

**Derived, never drawn.** A hand-drawn diagram is one person's reading
of the code; this disagrees with the reader when the reader is wrong.

The frame is followed by a legend giving every box its region, because
the frame alone cannot say everything: a widget sharing all four edges
with its parent is invisible in it. That coincidence is itself the
finding -- it means no padding at all -- so the legend keeps it
measurable rather than merely looked at.

`--size` is not a zoom. The TUI drops columns below a width threshold,
so a narrower capture measures a genuinely different layout.

Companion to the gallery, not a substitute. The gallery answers "is it
pretty"; the wireframe answers "is it consistent".

### Taking inventory

```bash
python3 scripts/tui_wireframe.py --inventory
python3 scripts/tui_wireframe.py --inventory --out tmp/design/after
```

One row per surface: container, origin, size, nesting depth, and how
many lines of CSS the screen class declares by itself. Where the
wireframe shows one screen's structure, the inventory puts every screen
on the same axes, which is the only way "these four widths belong to no
scale" becomes a fact rather than an impression.

Two columns are the ones to read. **Width, origin and height** should
match across the modals -- they all come from `QbitModal`, so a lone
outlier means a rule escaped the shared frame. **Own css** should be
`0` everywhere: a screen that declares its own block is re-deciding
what the stylesheet already decided.

Both default to `tmp/`, which is gitignored: these are working artefacts
of a design pass.

## Dependency vulnerabilities

`.github/workflows/security.yml` runs Google's
[osv-scanner](https://github.com/google/osv-scanner-action) on
`poetry.lock`: a pull request fails only on vulnerabilities it
introduces; pushes to `main` and the weekly run report everything, and
the SARIF goes to code scanning. Renovate also raises vulnerability
alerts from the same database.

A full scan that fails, after a push or on the schedule, blocks nothing:
the `notify` job sends the link to the run by `POST`, under `curl`'s default
content type, to the
`https://` address held in the repository's `OSV_ALERT_URL` Actions
secret. Without the secret it says so in its log and sends nothing. A pull
request never sends anything.

## Static analysis

```bash
make sast                          # report findings, exit 0
make sast SAST_STRICT=1            # exit 1 on any finding
make sast SAST_ENGINE=opengrep     # same rules, the other engine
```

Runs [Semgrep CE](https://github.com/semgrep/semgrep) over the
repository. Rule sources are listed in `.sast/sources`, each pinned to a
commit and trimmed to the Python, Dockerfile, YAML and GitHub Actions
rules: [semgrep-rules](https://github.com/semgrep/semgrep-rules) and
[Trail of Bits](https://github.com/trailofbits/semgrep-rules). They are
**downloaded at scan time into `~/.cache/sast` and never copied into the
repository** (the Semgrep Rules License forbids redistribution). One
house rule in `.sast/rules/` covers what they miss.

`scripts/sast.sh` installs the pinned Semgrep with `uv tool install`
(so `uv` must be on `PATH` the first time) and passes `--metrics=off`.
`SAST_ENGINE=opengrep` runs the pinned Opengrep instead, after
verifying its cosign signature (so `cosign` must be on `PATH`);
`tests/test_sast_engines.py` checks that both report the same findings.
Locally, the tests of a scanner (these, and the gitleaks ones) are skipped,
with the version found, when it is not the pinned one. With `CI` set, none
is skipped for its version.

CI runs the same script (`.github/workflows/security.yml`) on pull requests,
on `main` and weekly, and uploads the SARIF report to code scanning. The
repository variable `SAST_ENGINE` switches the engine. The job **reports
without failing**: a finding is a lead, not a verdict. A false positive
is silenced on its own line with `# nosemgrep: <rule-id>` and a one-line
reason above it; a rule that is noise for the whole codebase is dropped
with an `exclude` line in `.sast/sources`, with its reason.

Not part of `make check`: the first run downloads the engine and the
rules.

## Secret scanning

```bash
make secrets                      # the working tree
make secrets GITLEAKS_SCOPE=git   # every commit in history
```

Runs [gitleaks](https://github.com/gitleaks/gitleaks) against
`.gitleaks.toml`, preferring a locally installed binary and falling
back to the official container image. With neither available it
**fails** rather than skipping: a scanner that quietly does nothing
reports "clean" for the wrong reason.

The `check` job of `ci.yml` runs the tests of `.gitleaks.toml` with the
binary of the image the Makefile pins, and fails if one is skipped.

`GITLEAKS_SCOPE` is a qbit-ops word, not a gitleaks subcommand. The
target invokes `detect`, understood by every 8.x release -- the newer
`dir`/`git` subcommands do not exist before 8.18, and some distributions
still package an older 8.x.

The config extends the upstream ruleset and adds one project rule for
tracker announce URLs carrying a passkey -- this codebase's real
credential shape, and one entropy alone gets wrong in both directions.

Fixtures are allowlisted by **marker**, not by path: a fake secret is
spelled `UNMISTAKABLE-...`, so the scanner stays fully live on the test
files that carry them. Excluding `tests/` would blind it to exactly
where a real credential gets pasted while debugging.

Deliberately **not** part of `make check`. A secret scanner is
heuristic, and the blocking gates are reserved for deterministic rules
-- this one reports, a human judges.

The scan covers the working tree, not only what Git tracks -- an
ignored file still sits in plaintext on disk, and `git log` will never
show it to you. Local logs that record shell commands verbatim are the
usual culprit: a passkey typed into one command lands there.

Nothing in the working tree is excluded on the grounds of being
untracked, and that is the point. Where a local log is generated by
tooling that redacts credentials as it writes, the scan is what proves
the redaction still works -- a redactor nothing verifies is a belief,
not a control.

## Release validation

Versioning is fully automated by [Release Please](https://github.com/googleapis/release-please)
from [Conventional Commits](https://www.conventionalcommits.org)
(`feat:` → minor, `fix:` → patch, `feat!:`/`BREAKING CHANGE:` → minor
while pre-1.0). `qbit_ops.__version__` resolves at runtime via
`importlib.metadata.version("qbit-ops")`, never by reading
`pyproject.toml`.

The release PR is opened by `github-actions[bot]`, which the repository's
approval policy treats as a first-time contributor: its CI run stays in
*action required*, and ends as a failure if the PR is merged without
approving it. That run is optional. CI runs again on `main` once the
release commit lands, so either click *Approve and run* on the PR, or
merge and read the `main` run.

Before merging a deliberate release PR:

```bash
make check-version                              # pyproject.toml, manifest and server.json agreement
make check-dist                                  # build, validate and smoke the artifacts
make check-image check-install-script            # the image and the installer
make test-docker                                 # confirm all matrix entries pass
python3 scripts/check_qbit_matrix_freshness.py   # flag a STALE matrix (informational only)
```

Neither compatibility check auto-publishes or auto-merges -- both are
advisory input to a human decision.

The full suite runs once per tree. The merge queue plays it on the exact
content it is about to merge, on every supported Python and on Windows,
and a green run is written to a registry kept in Git notes
(`refs/notes/verified`). The push to `main` reads that registry (the
`verified` job of `ci.yml`) and skips the `check` and `windows` jobs when
this exact tree is in it. A commit that skipped the queue, such as the
release commit, is not in it: its push to `main` plays everything. So
does a push that cannot read the registry.

CI runs `make check-image` and `make check-install-script` (the `image`
and `installer` jobs of `ci.yml`) on every push to `main` and on the
merge queue, never on a pull request: a broken image or installer fails
a run on `main` rather than showing after a publication. They run beside
the release and do not block it: a version can ship before the `installer`
job ends.
`publish-container.yml` builds the image for the runner's architecture
and runs `--version` on it before it logs in to GHCR.

## Publishing to PyPI

Users install from PyPI (`uv tool install qbit-ops`), so every release
has to reach it. Publishing is automatic and hangs off the existing
Release Please flow -- there is no second versioning or release system:

```text
Conventional Commits on main
  -> Release Please opens a release PR
  -> merging it bumps the version, tags vX.Y.Z, creates the GitHub Release
  -> release-please.yml dispatches publish.yml with that tag, from that tag
  -> publish.yml builds, validates, and uploads to PyPI
```

The run starts from the release tag, not from `main`: the guard step
refuses any other ref, so the attestations name the tagged commit. The
`pypi` GitHub Environment therefore has to accept `v*` tags (a
deployment rule of type *tag*); one limited to `main` refuses the
`publish` job at start, with nothing uploaded.

Two constraints shape that wiring, and neither is optional:

- **`publish.yml` must stay non-reusable**, with the publish job defined
  in it. PyPI matches the `job_workflow_ref` OIDC claim against the
  workflow filename declared in the Trusted Publisher, and [reusable
  workflows are explicitly
  unsupported](https://docs.pypi.org/trusted-publishers/troubleshooting/):
  calling it through `workflow_call` fails with `invalid-publisher`.
- **The trigger is `workflow_dispatch`, not `on: release`.** Release
  Please creates the release with the default `GITHUB_TOKEN`, and
  [events raised by that token do not start another workflow
  run](https://docs.github.com/en/actions/concepts/security/github_token)
  -- an `on: release` trigger would silently never fire.
  `workflow_dispatch` is a documented exception to that rule, so
  `gh workflow run` from the release job does start it (which is why
  that job needs `actions: write`).

Uploading uses [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/)
over OIDC: the job requests `id-token: write`, runs in the `pypi`
GitHub Environment, and exchanges a short-lived token for upload
credentials. **No PyPI API token is stored in the repository.**

Before uploading, the workflow cross-checks the release tag against the
declared version (`scripts/check_version_sync.py --tag`), runs
`twine check --strict`, and installs the built wheel into a throwaway
virtualenv to confirm the `qbit-ops` console script actually runs.

To reproduce that locally:

```bash
make build        # wheel + sdist into dist/
make check-dist   # twine check, then install the wheel and run the entrypoint
```

`make check-dist` needs network access to resolve dependencies, so its
install smoke test is marked `network` and stays out of `make check`
and `make check-fast`.

Recovery path: a release whose publication failed for a reason outside
the workflow files (a PyPI or network error) is retried by re-running
the failed jobs of that run, which keeps its ref and its artifacts:

```bash
gh run list --workflow publish.yml --limit 3     # find the run id
gh run rerun <run-id> --failed
```

When the run can no longer be re-run, dispatch it again from the tag:
the upload step skips the files PyPI already lists and the rest of the
run carries on. The new run builds the files again, and stops before the
Homebrew tap if one differs from the file PyPI serves: bump the tap by hand
then, as [below](#homebrew-tap). This recovery needs a tag whose own
workflow has it: not v0.8.0 or an earlier one.

```bash
gh workflow run publish.yml --ref vX.Y.Z -f tag=vX.Y.Z
```

A dispatch without a release tag, or from another ref than that tag, is
refused before anything is written. The two publications are
independent: retry only the one that failed (`publish-container.yml`
the same way).

Both workflows read their own file from the tag, so a defect in a
workflow file cannot be fixed by dispatching a corrected one from
`main`, nor by a re-run. It takes a fix on `main` and a new release,
hence a new tag.

### Homebrew tap

Once PyPI has the release, two jobs of `publish.yml` move the tap.
`formula` checks that PyPI serves exactly the files this run built, points
the formula at the new sdist and refreshes its resources with
`brew update-python-resources`; it holds no secret, since resolving a
dependency can run its build code. `bump-tap` refuses a formula handed
over that changes more than the release and the `resource` blocks, then
opens a pull request on `LECOQQ/homebrew-qbit-ops`, which merges once the
tap's checks pass. One bump stays open at a time: the branch of the same
release is rebuilt, the older ones are closed, and a bump older than the
formula or than an open one opens nothing. An open bump to a release `main`
already has is closed. Branches of forks are ignored.

Homebrew builds every resource from source, with no compiler for Rust or C.
`tests/test_homebrew_closure.py` reads `poetry.lock` and fails when a
dependency of the CLI or of the TUI has no pure Python wheel, so the pull
request that brings it in turns red, not the release. Make the formula depend
on Homebrew's own package first, as it does for `pydantic`, then name it in
that test.

Look at the run after each release. A failure in `formula`, such as a
file on PyPI that is not the one built or a resource refresh that fails,
opens no pull request: the tap keeps the previous release. Re-run the
failed jobs after a network or service failure. A refresh that fails on a
dependency published less than a day ago passes once it is older: re-run
the job the next day. If `bump-tap` refused the formula because the tap's
`main` changed in between, or stopped because it moved while the bump was
pushed, dispatch the workflow again from the tag instead, since a re-run
judges the same file. A run that finds the bump of this release open
withdraws its auto-merge before pushing and sets it again for the commit
pushed; if the withdrawal fails, nothing is pushed: turn the auto-merge off
in the pull request, then dispatch. A formula refused by `bump-tap` leaves
the pull request as it was, so turn its auto-merge off before dispatching
again.

A step that is itself wrong is only fixed by the next tag: bump the tap by
hand, in this order, with `python3` 3.11 or later, then open a pull request
there.

```bash
brew update
brew tap lecoqq/qbit-ops
brew trust lecoqq/qbit-ops
cd "$(brew --repository lecoqq/qbit-ops)"
python3 /path/to/qbit-ops/scripts/bump_homebrew_formula.py \
  Formula/qbit-ops.rb --version X.Y.Z
brew update-python-resources --ignore-main-package-cooldown \
  lecoqq/qbit-ops/qbit-ops
```

`tap-token.yml` runs two checks: once a month that the tap token can
still write (nothing is created), and once a day that the formula is not
behind PyPI by more than 24 hours. The daily check holds no token. When
it is red, the formula trails PyPI, or the check could not read PyPI or
the formula: its log says which. For a late formula, look at the release's
`formula` and `bump-tap` jobs and at the pull request on the tap.

### MCP registry

After the upload, the `mcp-registry` job of `publish.yml` dispatches
`mcp-registry.yml` from the release tag, and that workflow sends
`server.json` to the [MCP registry](https://registry.modelcontextprotocol.io),
still in preview. It is a file of its own because the OIDC identity of a run
names its workflow file: the registry's publisher runs under another identity
than the upload to PyPI. Release Please moves the version in `server.json`,
and the registry ties the name in it to the `mcp-name` comment of the README
that PyPI shows. No secret is stored: the run exchanges its OIDC token with
the registry.

The listing is a run of its own: its failure does not turn the publication
run red, so look at it after each release, then at
<https://registry.modelcontextprotocol.io/v0/servers?search=qbit-ops>.

```bash
gh run list --workflow mcp-registry.yml --limit 3
```

After a network or registry error, or if it never started, dispatch it from
the tag; a version already listed with the same entry is accepted:

```bash
gh workflow run mcp-registry.yml --ref vX.Y.Z -f tag=vX.Y.Z
```

An entry the registry refuses is fixed on `main` and listed by the next
release, since the run reads `server.json` from the tag. This needs a tag
that holds `mcp-registry.yml`: not v0.8.0 or an earlier one.

`mcp-publisher` is pinned by version and archive digest; move both together,
after checking the signature of the new archive. With the archive and its
`.sigstore.json` file downloaded from the release:

```bash
cosign verify-blob \
  --bundle mcp-publisher_linux_amd64.tar.gz.sigstore.json \
  --certificate-identity \
  https://github.com/modelcontextprotocol/registry/.github/workflows/release.yml@refs/tags/vX.Y.Z \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  mcp-publisher_linux_amd64.tar.gz
sha256sum mcp-publisher_linux_amd64.tar.gz
```

## Guidelines

- Keep `--dry-run` as the default for any new modifying command.
- Preserve raw qBittorrent tracker URLs for API calls; only normalize
  for comparison and display.
- Never read secrets from CLI arguments -- use `.env`/environment
  variables, consistent with `src/qbit_ops/config.py`.
- Document new commands in [docs/COMMANDS.md](COMMANDS.md) and add a
  one-line feature bullet to the README if user-facing.

## Pytest markers

| Marker | Meaning |
|---|---|
| `tui` | Slow (Pilot-based) TUI tests -- see `pytest --collect-only -m tui -q` for the exact file list |
| `docker` | Requires a real Docker daemon + `QBIT_OPS_DOCKER_MATRIX=1` -- every test under `tests/integration/` |
| `capture` | Writes committed fixtures -- `test_matrix_capture.py` only (always also `docker`) |
| `network` | Reaches the network to resolve dependencies; run by `make check-dist` |
| `image` | Builds the container image locally; run by `make check-image` |
| `install` | Runs `scripts/install.sh` inside a disposable container; run by `make check-install-script` |

Enforced with `--strict-markers`: an unregistered marker is a
collection error, not a silent no-op.

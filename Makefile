# Purpose: Provide the complete workflow for the generated project.
# Scope: Standalone root Makefile of the generated composition.
# Composition: Rendered from starter-kit Makefile fragments.

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c
MAKEFLAGS += --no-print-directory
.DEFAULT_GOAL := help
# `check` and `check-fast` list their gates as prerequisites, in order.
.NOTPARALLEL:

PROJECT_NAME := qbit-ops
PROFILE := poc
STACK := python-cli

PY := poetry run

# Template engine used by `template-update`, pinned to the version the project
# was generated with. Override COPIER to use another invocation.
COPIER_VERSION := 9.19.1
COPIER ?= uvx --from copier==$(COPIER_VERSION) copier

# Declared apart so the long list below stays untouched; every .PHONY line counts.
.PHONY: vulns image image-scan check-versions template-update lock test-fast ci-gates ci-tests
.PHONY: site site-serve
.PHONY: test-newest-python
.PHONY: format-check typecheck arch-check deps-outdated deps-outdated-all deps-update deps-audit image-multiarch test-docker
.PHONY: demo-record-cli
.PHONY: sast secrets check-agents check-ai doctor env-attest info help install hooks-install run format lint check-shell test check-version check check-fast test-tui ci ci-entrypoint sync test-qbit-matrix test-qbit-version capture-qbit-fixtures docker-matrix-doctor check-docs check-translation check-dist check-image check-install-script build worktree-new worktree-clean clean demo-up demo-tui demo-transfer demo-reset demo-record demo-beautify demo-down demo-doctor

DEMO_COMPOSE := docker compose -f demo/compose.yml --project-name qbit-ops-demo
DEMO_ENV_FILE := $(CURDIR)/demo/qbit-ops.env
# Put before a demo command in the same shell line. A variable of the shell
# wins over the env file, so none of the user's QBIT_* stays.
DEMO_ONLY := unset $$(env | sed -n 's/^\(QBIT_[A-Za-z0-9_]*\)=.*/\1/p'); export QBIT_OPS_ENV_FILE="$(DEMO_ENV_FILE)"

# One command-line recording per recipe, `demo/cli-<story>.tape`.
CLI_STORIES := passkey tracker stalled space
# Seconds a fresh demo gets to announce to its trackers before a recording.
DEMO_SETTLE := 20

# One hue per still, all from beautify's aurora/nebula family: same
# near-black base, same halo geometry, only the tint changes. Six
# unrelated backgrounds would read as six projects; six shades of one
# family read as one product that took the trouble.
#
# Warm and cool alternate down the README grid so no two neighbours
# clash, and `preview` -- the frozen "here is what would change" --
# takes the crimson: it is the frame that carries the whole thesis.
BEAUTIFY_SHOTS := overview:aurora-teal torrents:aurora-gold \
                  search:aurora-cyan filters:nebula-rose \
                  details:aurora-purple preview:nebula-crimson

# The hero GIF opens on the Overview, so it takes the Overview's tint.
BEAUTIFY_HERO := aurora-teal

# `--radius` is in the pixels because GitHub strips
# `style="border-radius"` from rendered Markdown.
BEAUTIFY_FRAME := --frame macos-dark --radius 2%

.sync-stamp: pyproject.toml poetry.lock
	@poetry install --sync --extras "tui mcp" --no-interaction
	@touch .sync-stamp

sync: .sync-stamp ## dev: Sync the virtualenv when pyproject.toml or poetry.lock changes

# Docker and its compose plugin are only reported: the Docker matrix needs
# Docker, the demo also needs compose, and their doctor aliases (below) make
# the absence of what they need block.
doctor: ## diag: Check required local tools (Docker is only reported, unless a target needs it)
	@missing=0; \
	for command in git make python3 poetry; do \
		if command -v "$$command" >/dev/null 2>&1; then \
			printf '[OK] %s\n' "$$command"; \
		else \
			printf '[MISSING] %s\n' "$$command" >&2; \
			missing=1; \
		fi; \
	done; \
	problem=""; strict=""; \
	if ! command -v docker >/dev/null 2>&1; then \
		problem="docker CLI not found (the Docker matrix and the demo need it)"; \
		strict="$(DOCTOR_NEEDS_DOCKER)"; \
	elif ! docker version >/dev/null 2>&1; then \
		problem="docker daemon not reachable (the Docker matrix and the demo need it)"; \
		strict="$(DOCTOR_NEEDS_DOCKER)"; \
	elif ! docker compose version >/dev/null 2>&1; then \
		problem="docker compose plugin not found (only the demo needs it)"; \
		strict="$(DOCTOR_NEEDS_COMPOSE)"; \
	else \
		printf '[OK] docker, docker compose\n'; \
	fi; \
	if [ -n "$$problem" ] && [ -n "$$strict" ]; then \
		printf '[MISSING] %s\n' "$$problem" >&2; \
		missing=1; \
	elif [ -n "$$problem" ]; then \
		printf '[OPTIONAL] %s\n' "$$problem"; \
	fi; \
	exit "$$missing"

env-attest: ## diag: Prove this checkout's commands exercise its own src/, not another worktree's
	@$(PY) python scripts/env_attest.py --root .

info: ## diag: Show project and environment information
	@printf 'Project: %s\n' "$(PROJECT_NAME)"
	@printf 'Version: %s\n' "$$(poetry version -s 2>/dev/null || echo unknown)"
	@printf 'Profile: %s\n' "$(PROFILE)"
	@printf 'Stack: %s\n' "$(STACK)"
	@printf 'Python: %s\n' "$$(python3 --version 2>&1)"
	@printf 'Branch: %s\n' "$$(git branch --show-current 2>/dev/null || true)"

lock: ## dev: Create or refresh poetry.lock when missing or out of step with pyproject.toml
	@poetry check --lock >/dev/null 2>&1 || poetry lock

# Copier exits 0 on a merge conflict, so the recipe looks for the conflict
# itself. The marker is assembled so that this file never matches it.
template-update: ## dev: Apply a newer version of the project template (VCS_REF=<tag> to choose it; clean tree required)
	@if [ -n "$$(git status --porcelain)" ]; then \
		printf 'ERROR: the working tree is not clean; commit or stash first.\n' >&2; \
		exit 1; \
	fi
	@$(COPIER) update --defaults $(if $(VCS_REF),--vcs-ref $(VCS_REF))
	@marker='<<<<<<<'; \
	unmerged="$$(git diff --name-only --diff-filter=U)"; \
	marked="$$(grep -rIl --exclude-dir=.git --exclude-dir=.venv --exclude-dir=.venv-newest --exclude-dir=node_modules -e "$$marker before updating" . || true)"; \
	if [ -n "$$unmerged$$marked" ]; then \
		printf 'ERROR: the update left conflicts; resolve them, then commit:\n%s\n%s\n' "$$unmerged" "$$marked" >&2; \
		exit 1; \
	fi
	@if [ -f poetry.lock ] && ! git diff --quiet HEAD -- pyproject.toml; then \
		printf 'pyproject.toml changed: refreshing poetry.lock\n'; \
		$(MAKE) lock; \
	fi

# One help section per category tag. Every documented target carries
# exactly one of dev/qa/use/diag, enforced by tests/test_makefile_help.py
# so a new target cannot silently vanish from `make help` by forgetting
# its tag.
define help_section
@echo "$(1):"
@grep -hE '^[a-zA-Z0-9_-]+:.*?## $(2): ' $(MAKEFILE_LIST) \
	| sort -t: -k1,1 \
	| awk 'BEGIN {FS = ":.*?## $(2): "}; {printf "  \033[36m%-24s\033[0m %s\n", $$1, $$2}'
@echo ""
endef

help: ## diag: Show this help
	$(call help_section,Development,dev)
	$(call help_section,Quality,qa)
	$(call help_section,Local usage,use)
	$(call help_section,Diagnostics,diag)

install: doctor ## dev: Install dependencies and configure Git hooks
	@poetry install --extras "tui mcp"
	@touch .sync-stamp
	@$(PY) pre-commit install

hooks-install: ## dev: Reinstall the Git hooks (pre-commit, commit-msg and pre-push)
	@$(PY) pre-commit install

run: ## use: Run the application
	@$(PY) python -m qbit_ops.cli.app

format: ## qa: Format and fix Python files
	@$(PY) ruff check --fix demo scripts src tests
	@$(PY) black demo scripts src tests

lint: ## qa: Check Python lint rules without modifying files
	@$(PY) ruff check demo scripts src tests

format-check: ## qa: Check Python formatting without modifying files
	@$(PY) black --check demo scripts src tests

typecheck: ## qa: Run static Python type checking
	@$(PY) pyright

# The architecture contracts are AST tests, not an import-linter configuration:
# this runs them alone, and `test` runs them again with the rest.
ARCH_TESTS := tests/test_layering.py tests/test_package_layout.py tests/test_qbit_architecture.py tests/test_qbit_boundary.py tests/test_search_architecture.py tests/test_cli_architecture.py

arch-check: ## qa: Check the layering and package-boundary contracts of the architecture
	@$(PY) pytest $(ARCH_TESTS)

# Prefer a local shellcheck; fall back to the official image so the
# target still works without one installed. GitHub's ubuntu-latest
# runner ships shellcheck already, so CI never takes the Docker path.
# The tool images are pinned `tag@digest`: Renovate moves both together.
# renovate: datasource=docker depName=koalaman/shellcheck
SHELLCHECK_VERSION := v0.12.0@sha256:58f379f5dc85dd049c9795f66706745f7cf9c8638f5149f4a5b87c0d42de4149
SHELLCHECK_IMAGE := koalaman/shellcheck:$(SHELLCHECK_VERSION)

check-shell: ## qa: Lint scripts/install.sh with ShellCheck
	@if command -v shellcheck >/dev/null 2>&1; then \
		shellcheck --shell=sh scripts/install.sh; \
	elif command -v docker >/dev/null 2>&1; then \
		docker run --rm -v "$(CURDIR):/mnt" -w /mnt $(SHELLCHECK_IMAGE) \
			--shell=sh scripts/install.sh; \
	else \
		printf 'MISSING: shellcheck. Install it (https://www.shellcheck.net) or provide Docker.\n' >&2; \
		exit 1; \
	fi

# Hermetic suites run under xdist; the Docker matrix targets below stay
# serial on purpose -- they drive one shared disposable container.
PYTEST_PARALLEL := -n auto
# One part of the tests, `1/2` or `2/2`: CI plays them side by side.
TEST_SLICE ?=

test: ## qa: Run Python tests (TEST_SLICE=1/2 for the first of two parts)
	@$(PY) pytest $(PYTEST_PARALLEL) $(if $(TEST_SLICE),--slice $(TEST_SLICE)) -m "not network and not image and not install"

deps-outdated: ## qa: List updates allowed by the declared ranges
	@poetry update --dry-run

deps-outdated-all: ## qa: List every top-level update, including major versions
	@poetry show --outdated --top-level

deps-update: ## dev: Update within the declared ranges, then run every check
	@poetry update
	@$(MAKE) check

# Same check as `vulns`, under the name the template gives it: both audit the
# versions of poetry.lock, with osv-scanner.
deps-audit: vulns ## qa: Audit the dependencies for known vulnerabilities (needs the network)

check-version: ## qa: Verify pyproject.toml, the Release Please manifest and server.json agree
	@python3 scripts/check_version_sync.py

check-versions: ## qa: Verify that Dockerfiles, workflows and manifests follow the version pins
	@python3 scripts/check_tool_versions.py

check-docs: ## qa: Verify every Markdown link, anchor and repo-anchored path reference resolves
	@python3 scripts/check_doc_links.py

# Prefer a local gitleaks; fall back to the official image so the target
# works on a machine that has Docker and nothing else. Neither present
# is an error, never a skip: a secret scanner that quietly does nothing
# reports "clean" for the wrong reason.
# renovate: datasource=docker depName=zricethezav/gitleaks
GITLEAKS_VERSION := v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f
GITLEAKS_IMAGE := zricethezav/gitleaks:$(GITLEAKS_VERSION)

# `detect` rather than the newer `dir`/`git` subcommands: those do not
# exist before gitleaks 8.18, and Ubuntu still ships 8.16. `detect` is
# understood by every 8.x, verified on 8.16 and 8.30 against this same
# config -- so the scope stays a qbit-ops word and gitleaks' own verb
# churn stops being the caller's problem.
GITLEAKS_SCOPE ?= dir
GITLEAKS_SOURCE_FLAGS = $(if $(filter dir,$(GITLEAKS_SCOPE)),--no-git,)

secrets: ## qa: Scan for committed credentials with gitleaks (GITLEAKS_SCOPE=dir|git)
	@case "$(GITLEAKS_SCOPE)" in \
		dir|git) ;; \
		*) printf "Unknown GITLEAKS_SCOPE '%s'. Use 'dir' (working tree) or 'git' (history).\\n" "$(GITLEAKS_SCOPE)" >&2; exit 2 ;; \
	esac
	@if command -v gitleaks >/dev/null 2>&1; then \
		gitleaks detect --source . $(GITLEAKS_SOURCE_FLAGS) \
			-c .gitleaks.toml --no-banner --redact; \
	elif command -v docker >/dev/null 2>&1; then \
		docker run --rm -v "$(CURDIR):/repo" -w /repo $(GITLEAKS_IMAGE) \
			detect --source . $(GITLEAKS_SOURCE_FLAGS) \
			-c /repo/.gitleaks.toml --no-banner --redact; \
	else \
		printf 'MISSING: gitleaks. Install it (https://github.com/gitleaks/gitleaks) or provide Docker.\n' >&2; \
		exit 1; \
	fi

# osv-scanner: the local binary when installed, else its official image.
# `scripts/osv_gate.py` turns the report into a verdict: a vulnerability in a
# locked dependency fails, one in the operating system of an image is listed.
# renovate: datasource=docker depName=ghcr.io/google/osv-scanner
OSV_VERSION := v2.8.1@sha256:d643fe87a1690564aad3675d994a2b602b03ac8284f54ee832b2222d0c0c2612
OSV_IMAGE := ghcr.io/google/osv-scanner:$(OSV_VERSION)
OSV_LOCKFILES := poetry.lock
OSV_TMP := .osv

vulns: ## qa: Scan the lockfiles for known vulnerabilities with osv-scanner (needs the network)
	@for lock in $(OSV_LOCKFILES); do \
		test -f "$$lock" || { printf 'ERROR: %s is missing; run `make install` to create it.\n' "$$lock" >&2; exit 1; }; \
	done
	@rm -rf $(OSV_TMP) && mkdir -p $(OSV_TMP)
	@flags=""; for lock in $(OSV_LOCKFILES); do flags="$$flags --lockfile $$lock"; done; \
	if command -v osv-scanner >/dev/null 2>&1; then \
		osv-scanner scan source $$flags --format json --verbosity error > $(OSV_TMP)/lockfiles.json || true; \
	elif command -v docker >/dev/null 2>&1; then \
		docker run --rm -v "$(CURDIR):/src:ro" -w /src $(OSV_IMAGE) \
			scan source $$flags --format json --verbosity error > $(OSV_TMP)/lockfiles.json || true; \
	else \
		printf 'MISSING: osv-scanner. Install it (https://google.github.io/osv-scanner/) or provide Docker.\n' >&2; \
		rm -rf $(OSV_TMP); exit 1; \
	fi; \
	status=0; \
	python3 scripts/osv_gate.py --label lockfiles $(OSV_TMP)/lockfiles.json || status=$$?; \
	rm -rf $(OSV_TMP); exit $$status

sast: ## qa: Scan the code with Semgrep CE (SAST_ENGINE=opengrep for Opengrep; SAST_STRICT=1 fails on findings; needs uv and the network once)
	@scripts/sast.sh

check-translation: ## qa: Verify the French files name the English versions they translate
	@python3 scripts/check_readme_translation.py

# Zensical runs on its own, like Copier above: nothing in src/ or in the tests
# imports it, so it stays out of poetry.lock and of the contributor install.
# renovate: datasource=pypi depName=zensical
ZENSICAL_VERSION := 0.1.8
ZENSICAL ?= uvx --from zensical==$(ZENSICAL_VERSION) zensical

site: ## qa: Build the project site from docs/ into site/, failing on a broken link, a missing media file or an old anchor that leads nowhere (needs uv and the network once)
	@$(ZENSICAL) build --clean --strict
	@python3 scripts/check_site_files.py

site-serve: ## use: Preview the project site on localhost:8000, reloaded on every change (needs uv and the network once)
	@$(ZENSICAL) serve

check-ai: ## qa: Enforce AI hygiene -- provenance, generated artefacts, house style
	@python3 scripts/check_ai_hygiene.py

check-agents: ## qa: Run the agent control-plane's own invariants (no-op without .agents/ or agent-harness)
	@if [ ! -d .agents ]; then printf 'SKIP: no .agents/ in this checkout.\n'; \
	elif ! command -v agent-harness >/dev/null 2>&1; then \
		printf 'SKIP: agent-harness is not installed; .agents/ is not checked.\n'; \
	else agent-harness check; fi

build: sync ## dev: Build the wheel and sdist into dist/
	@rm -rf dist
	@poetry build

check-dist: build ## qa: Validate the built artifacts and smoke-test the installed entrypoint (needs network)
	@$(PY) twine check --strict dist/*
	@$(PY) pytest tests/test_distribution.py

check-image: sync ## qa: Build the container image locally and verify its entrypoint and OCI labels (needs Docker)
	@$(PY) pytest -m image tests/test_docker_distribution.py

IMAGE ?= qbit-ops:local

# The image installs from poetry.lock: `lock` creates a missing one or
# refreshes a stale one first.
image: lock ## use: Build the container image for this machine (IMAGE=<name:tag>)
	@docker build \
		--build-arg VERSION="$$(poetry version -s)" \
		--build-arg REVISION="$$(git rev-parse HEAD 2>/dev/null || echo unknown)" \
		--build-arg CREATED="$$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
		-t $(IMAGE) .

# The platforms `publish-container.yml` builds for.
PLATFORMS ?= linux/amd64,linux/arm64

image-multiarch: lock ## qa: Build the image for amd64 and arm64 without pushing (needs buildx and QEMU)
	@docker buildx build --platform $(PLATFORMS) \
		--build-arg VERSION="$$(poetry version -s)" \
		--build-arg REVISION="$$(git rev-parse HEAD 2>/dev/null || echo unknown)" \
		--build-arg CREATED="$$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
		-t $(IMAGE) .

# hadolint judges the Dockerfile, Trivy reports the HIGH and CRITICAL
# vulnerabilities of the built image. Both: the local binary when installed,
# else the official image, pinned like the other tool images.
# renovate: datasource=docker depName=hadolint/hadolint
HADOLINT_VERSION := v2.17.0@sha256:fcfb13bca1f605f3eb57d6afe57feb3451d1d4cbdfee1d3bdeeb3e7275b0f569
HADOLINT_IMAGE := hadolint/hadolint:$(HADOLINT_VERSION)
# renovate: datasource=docker depName=aquasec/trivy
TRIVY_VERSION := 0.76.1@sha256:790fd66d1697395d8693d1acaa1ea702406a20f109b6fc7bac8db623eca6c06c
TRIVY_IMAGE := aquasec/trivy:$(TRIVY_VERSION)

# Trivy never fails the scan: the base image moves with Renovate. The archive
# travels on the standard input, never through a mounted path: on a CI runner
# the Docker daemon is the host's, and a path of the job container does not
# exist for it.
image-scan: image ## qa: Lint the Dockerfile with hadolint, then report the HIGH and CRITICAL vulnerabilities of the built image with Trivy (needs Docker)
	@if command -v hadolint >/dev/null 2>&1; then \
		hadolint Dockerfile; \
	else \
		docker run --rm -i $(HADOLINT_IMAGE) < Dockerfile; \
	fi
	@if command -v trivy >/dev/null 2>&1; then \
		trivy image --severity HIGH,CRITICAL --exit-code 0 $(IMAGE); \
	else \
		docker save $(IMAGE) | docker run --rm -i --entrypoint sh $(TRIVY_IMAGE) -c \
			'cat > /tmp/image.tar && exec trivy image --input /tmp/image.tar --severity HIGH,CRITICAL --exit-code 0'; \
	fi

check-install-script: sync ## qa: Run scripts/install.sh end-to-end inside disposable containers (needs Docker and the network)
	@$(PY) pytest -m install tests/test_install_script.py

# The gates `check` and `check-fast` share, in order: they differ only by the
# tests they end on, so a gate added here reaches both.
CHECK_TARGETS := sync lint format-check typecheck check-shell check-version check-versions check-docs check-translation check-ai check-agents

check: $(CHECK_TARGETS) test ## qa: Run all required quality checks (full TUI suite, no Docker) -- the push/PR gate

check-fast: $(CHECK_TARGETS) test-fast ## qa: Fast local checkpoint: the same gates as `check`, minus the TUI block (not a substitute for `make check`)
# Said on the pytest line of `test-fast`: only after a green run, and the two
# gates stay line for line the same outside pytest.
check-fast: FAST_REPORT = && printf 'check-fast skipped the TUI tests (make test-tui, or make check) and the Docker, network, image and install tests.\n'

test-fast: ## qa: Run the hermetic tests that are neither TUI, Docker, network, image nor install
	@$(PY) pytest $(PYTEST_PARALLEL) -m "not tui and not docker and not network and not image and not install" $(FAST_REPORT)

# The newest Python the project supports, the one the image ships and CI runs.
# It gets a virtualenv of its own, outside `.venv/` (a `.venv/` that appears
# becomes the usual one), rebuilt on each run so that the interpreter is the one
# asked for. Poetry can ignore VIRTUAL_ENV (`env use`, a conda base): the
# settings on its line make it write there, and the usual one is left alone.
PYTHON_NEWEST ?= python$(shell cat .python-version)
NEWEST_VENV = $(CURDIR)/.venv-newest
TESTS ?=

test-newest-python: ## qa: Run the test files changed since origin/main on the newest supported Python (TESTS=... to choose)
	@$(PYTHON_NEWEST) -c '' >/dev/null 2>&1 || { \
		printf 'MISSING: $(PYTHON_NEWEST), the newest Python the project supports. Install it yourself (your package manager, or `uv python install`), or name it with PYTHON_NEWEST=/path/to/python. This target downloads no interpreter.\n' >&2; \
		exit 1; \
	}
	@tests="$(TESTS)"; \
	if [ -z "$$tests" ]; then \
		base="$$(git merge-base origin/main HEAD)" || { \
			printf 'NOTHING RUN: cannot tell what changed since origin/main (no common commit with HEAD, or no origin/main). Fetch it, or name the files: make test-newest-python TESTS="tests/test_x.py".\n' >&2; \
			exit 1; \
		}; \
		tests="$$({ git diff --name-only --diff-filter=d "$$base" -- 'tests/*test_*.py'; \
			git ls-files --others --exclude-standard -- 'tests/*test_*.py'; } | sort -u)"; \
	fi; \
	if [ -z "$$tests" ]; then \
		printf 'NOTHING RUN: no test file changed since origin/main. Name them: make test-newest-python TESTS="tests/test_x.py".\n'; \
		exit 0; \
	fi; \
	$(PYTHON_NEWEST) -m venv --clear "$(NEWEST_VENV)"; \
	VIRTUAL_ENV="$(NEWEST_VENV)" CONDA_DEFAULT_ENV= POETRY_VIRTUALENVS_PATH="$(NEWEST_VENV)/envs" \
		poetry install --extras "tui mcp" --no-interaction; \
	"$(NEWEST_VENV)/bin/python" -m pytest $(PYTEST_PARALLEL) \
		-m "not docker and not network and not image and not install" $$tests

test-tui: sync ## qa: Run the complete TUI suite (mutation lifecycle, concurrency, security, audit) -- never touches qBittorrent or Docker
	@$(PY) pytest $(PYTEST_PARALLEL) tests/test_tui_app.py tests/test_tui_architecture.py tests/test_tui_bulk_mutation_audit.py tests/test_tui_canvas_actions.py tests/test_tui_canvas_add.py tests/test_tui_canvas_app.py tests/test_tui_canvas_backup.py tests/test_tui_canvas_delete_links.py tests/test_tui_canvas_drawing.py tests/test_tui_canvas_find_files.py tests/test_tui_canvas_footers.py tests/test_tui_canvas_globe.py tests/test_tui_canvas_halted.py tests/test_tui_canvas_history.py tests/test_tui_canvas_instances.py tests/test_tui_canvas_links.py tests/test_tui_canvas_narrow.py tests/test_tui_canvas_settings.py tests/test_tui_canvas_shell.py tests/test_tui_canvas_space.py tests/test_tui_canvas_together.py tests/test_tui_canvas_torrents.py tests/test_tui_canvas_trackers.py tests/test_tui_canvas_unauthorized.py tests/test_tui_cli.py tests/test_tui_data.py tests/test_tui_dots.py tests/test_tui_gallery.py tests/test_tui_overview_model.py tests/test_tui_overview_windows.py tests/test_profile_tui_table.py tests/test_tui_security.py tests/test_tui_server_text.py tests/test_tui_setup.py tests/test_tui_state.py tests/test_tui_table_performance.py tests/test_tui_value_form.py

ci: ## qa: Run CI checks (install, lint, tests, CLI entrypoint)
	@poetry install --extras "tui mcp" --no-interaction --no-ansi
	@$(MAKE) check
	@$(MAKE) ci-entrypoint

# The two halves of `make ci`, for the jobs of ci.yml that share it.
ci-gates: ## qa: Run the CI checks other than the tests
	@poetry install --extras "tui mcp" --no-interaction --no-ansi
	@$(MAKE) $(CHECK_TARGETS)
	@$(MAKE) ci-entrypoint

ci-tests: ## qa: Run the CI tests (TEST_SLICE=1/2 for the first of two parts)
	@poetry install --extras "tui mcp" --no-interaction --no-ansi
	@$(MAKE) test

ci-entrypoint: ## qa: Verify the CLI entrypoint responds
	@$(PY) qbit-ops --help

worktree-new: ## dev: Create a branch, worktree and venv for a feature: make worktree-new FEATURE=<slug>
	@test -n "$(FEATURE)" || { printf 'Usage: make worktree-new FEATURE=<slug>\n' >&2; exit 1; }
	@python3 scripts/worktree_new.py "$(FEATURE)"

worktree-clean: ## dev: Remove a feature worktree and its merged branch: make worktree-clean FEATURE=<slug>
	@test -n "$(FEATURE)" || { printf 'Usage: make worktree-clean FEATURE=<slug>\n' >&2; exit 1; }
	@python3 scripts/worktree_clean.py "$(FEATURE)"

clean: ## dev: Remove locally generated, reproducible artifacts (safe, idempotent -- never touches .venv, .git, .env, or committed fixtures)
	@find demo scripts src tests -type d -name "__pycache__" -exec rm -rf {} +
	@find demo scripts src tests -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete
	@rm -rf .pytest_cache .ruff_cache .mypy_cache
	@if [ -d .pyright ]; then rm -rf .pyright; fi
	@rm -f .coverage
	@rm -f .coverage.*
	@rm -rf htmlcov
	@rm -rf build dist
	@rm -rf site .cache .venv-newest
	@find . -maxdepth 2 -type d -name "*.egg-info" \
		-not -path "./.venv/*" -not -path "./venv/*" -exec rm -rf {} +
	@printf 'Cleaned local caches and build artifacts.\n'

# Aliases of `doctor` for the targets that cannot run without Docker.
docker-matrix-doctor: doctor ## diag: Alias of doctor where Docker is required (the qBittorrent version matrix)
demo-doctor: doctor ## diag: Alias of doctor where Docker is required (the demo)
docker-matrix-doctor demo-doctor: DOCTOR_NEEDS_DOCKER = 1
demo-doctor: DOCTOR_NEEDS_COMPOSE = 1

demo-up: demo-doctor sync ## use: Generate demo fixtures, start the disposable qBittorrent instances, seed and pair them
	@$(PY) python demo/generate_fixtures.py
	@DEMO_UID=$$(id -u) DEMO_GID=$$(id -g) $(DEMO_COMPOSE) up -d
	@$(PY) python demo/seed_instance.py
	@$(PY) python demo/arm_transfer.py
	@printf '\nNext: make demo-tui | make demo-record | make demo-down\n'

demo-tui: demo-transfer ## use: Launch the qbit-ops TUI against the demo instance only
	@$(DEMO_ONLY); $(PY) python demo/assert_demo_target.py && $(PY) qbit-ops tui

demo-transfer: demo-doctor sync ## use: Restart the live seeder -> leecher transfer so the Overview graph is fresh
	@$(PY) python demo/arm_transfer.py

demo-reset: demo-down ## use: Destroy and recreate the demo instance from scratch
	@rm -rf demo/generated
	@$(MAKE) demo-up

demo-record: demo-transfer ## use: Record the hero GIF and the README stills with VHS
	@if ! command -v vhs >/dev/null 2>&1; then \
		printf '[MISSING] vhs not found -- install from https://github.com/charmbracelet/vhs\n' >&2; \
		exit 1; \
	fi
	@mkdir -p demo/output
	@$(DEMO_ONLY); vhs demo/tui.tape
	@printf '\nRe-arming the transfer: the hero tape outlives it, and the\nstills open on the same rate graph.\n\n'
	@$(PY) python demo/arm_transfer.py
	@$(DEMO_ONLY); vhs demo/shots.tape
	@rm -f demo/output/_shots-throwaway.gif
	@printf '\n'
	@ls -la demo/output/*.gif demo/output/*.png 2>/dev/null | awk '{printf "  %-46s %s\n", $$9, $$5}'
	@printf '\nNext: make demo-beautify\n'

# Each story starts from a fresh demo, and the last one leaves a fresh one
# too: three of them change it.
# `faststart` lets a browser play a video before it has all of it.
demo-record-cli: demo-doctor sync ## use: Record the command-line stories with VHS, each on a fresh demo
	@for tool in vhs ffmpeg; do \
		command -v "$$tool" >/dev/null 2>&1 || { printf '[MISSING] %s not found\n' "$$tool" >&2; exit 1; }; \
	done
	@mkdir -p demo/output
	@set -e; for story in $(CLI_STORIES); do \
		$(MAKE) demo-reset; \
		sleep $(DEMO_SETTLE); \
		$(DEMO_ONLY); \
		PATH="$$(poetry env info --path)/bin:$$PATH" vhs "demo/cli-$$story.tape"; \
		ffmpeg -y -v error -i "demo/output/cli-$$story.mp4" -c copy -movflags +faststart \
			demo/output/_faststart.mp4; \
		mv demo/output/_faststart.mp4 "demo/output/cli-$$story.mp4"; \
	done; \
	$(MAKE) demo-reset
	@ls -la demo/output/cli-* | awk '{printf "  %-46s %s\n", $$9, $$5}'

demo-beautify: ## use: Compose the recorded captures for the README
	@if ! command -v beautify >/dev/null 2>&1; then \
		printf '[MISSING] beautify not found -- install it and put it on PATH\n' >&2; \
		exit 1; \
	fi
	@for pair in $(BEAUTIFY_SHOTS); do \
		name=$${pair%%:*}; hue=$${pair##*:}; \
		if [ ! -f "demo/output/$$name.png" ]; then \
			printf '[SKIP] %s.png -- not recorded\n' "$$name" >&2; \
			continue; \
		fi; \
		beautify render "demo/output/$$name.png" \
			--background "$$hue" $(BEAUTIFY_FRAME) --format webp --quiet --force \
			--output "demo/output/$$name.webp"; \
	done
	@if [ -f demo/output/qbit-ops-demo.gif ]; then \
		beautify render demo/output/qbit-ops-demo.gif \
			--background $(BEAUTIFY_HERO) $(BEAUTIFY_FRAME) --quiet --force \
			--output demo/output/qbit-ops-hero.gif; \
	else \
		printf '[SKIP] qbit-ops-demo.gif -- not recorded\n' >&2; \
	fi
	# 1200x630, not the 1280x640 GitHub recommends: that is 2:1, and every
	# platform that actually unfurls the card -- Slack, X, LinkedIn --
	# expects 1.91:1 and crops anything else. GitHub only requires
	# 640x320, which this clears twice over, so one size serves both.
	@if [ -f demo/output/overview.png ]; then \
		beautify render demo/output/overview.png --canvas 1200x630 \
			--background $(BEAUTIFY_HERO) $(BEAUTIFY_FRAME) \
			--format png --quiet --force \
			--output demo/output/social-preview.png; \
	fi
	@printf '\n'
	@ls -la demo/output/*.webp demo/output/*hero.gif demo/output/social-preview.png \
		2>/dev/null | awk '{printf "  %-46s %s\n", $$9, $$5}'

demo-down: ## use: Stop and remove the demo containers, network, and all qBittorrent state
	@$(DEMO_COMPOSE) down -v --remove-orphans
	@rm -rf demo/generated/config demo/generated/downloads demo/generated/leecher-config demo/generated/leecher-downloads

test-docker: docker-matrix-doctor ## qa: Run the tests marked `docker` against disposable containers (needs Docker, not part of `make check`; QBIT_MATRIX_ID=<id> limits it to one matrix entry; never writes captured fixtures -- see `capture-qbit-fixtures`)
	@if [ -n "$(QBIT_MATRIX_ID)" ]; then \
		printf 'Running the qBittorrent Docker matrix entry %s against a disposable container.\n' "$(QBIT_MATRIX_ID)"; \
	else \
		printf 'Running the full qBittorrent Docker matrix against disposable containers on a dedicated Docker network.\n'; \
	fi
	@printf 'No repository .env, no ~/.config/qbit-ops/.env, no real qBittorrent host is used.\n'
	@QBIT_OPS_DOCKER_MATRIX=1 $(if $(QBIT_MATRIX_ID),QBIT_MATRIX_ID=$(QBIT_MATRIX_ID)) $(PY) pytest tests/integration -m "docker and not capture" -q; \
	status=$$?; \
	leaked=$$(docker ps -aq --filter "label=qbit-ops.harness" 2>/dev/null | wc -l); \
	if [ "$$leaked" -ne 0 ]; then \
		printf '[LEAK] %s disposable container(s) still present after teardown\n' "$$leaked" >&2; \
		exit 1; \
	fi; \
	exit $$status

# Older names of `test-docker`, kept as aliases.
test-qbit-matrix: test-docker ## qa: Alias of test-docker (the full matrix)

test-qbit-version: ## qa: Alias of test-docker for one entry: make test-qbit-version QBIT_MATRIX_ID=<id>
	@if [ -z "$(QBIT_MATRIX_ID)" ]; then \
		printf 'Usage: make test-qbit-version QBIT_MATRIX_ID=<id>\n' >&2; \
		printf 'Known ids:\n' >&2; \
		grep '^id = ' src/qbit_core/data/qbittorrent-matrix.toml >&2 || true; \
		exit 1; \
	fi
	@$(MAKE) --no-print-directory test-docker

capture-qbit-fixtures: docker-matrix-doctor ## qa: Capture authentic payload fixtures for one matrix entry: make capture-qbit-fixtures QBIT_MATRIX_ID=<id> (the only target that writes committed fixtures)
	@if [ -z "$(QBIT_MATRIX_ID)" ]; then \
		printf 'Usage: make capture-qbit-fixtures QBIT_MATRIX_ID=<id>\n' >&2; \
		printf 'Known ids:\n' >&2; \
		grep '^id = ' src/qbit_core/data/qbittorrent-matrix.toml >&2 || true; \
		exit 1; \
	fi
	@printf 'Capturing payload fixtures for %s from a disposable container.\n' "$(QBIT_MATRIX_ID)"
	@printf 'Fixtures land under tests/compatibility/fixtures/captured-container/%s/ -- review before committing.\n' "$(QBIT_MATRIX_ID)"
	@QBIT_OPS_DOCKER_MATRIX=1 QBIT_MATRIX_ID=$(QBIT_MATRIX_ID) $(PY) pytest tests/integration -m capture -q; \
	status=$$?; \
	leaked=$$(docker ps -aq --filter "label=qbit-ops.harness" 2>/dev/null | wc -l); \
	if [ "$$leaked" -ne 0 ]; then \
		printf '[LEAK] %s disposable container(s) still present after teardown\n' "$$leaked" >&2; \
		exit 1; \
	fi; \
	exit $$status

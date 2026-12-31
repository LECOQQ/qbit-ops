# Packaging only: the container runs exactly the `qbit-ops` CLI the
# Python package installs, with no Docker-specific mode or wrapper.
#
# Two stages so Poetry and the build tooling never reach the runtime image,
# which receives a ready virtualenv. Poetry is the version of .poetry-version
# (its single source, also read by the CI), and the dependencies are the
# locked ones, not whatever PyPI resolves today.

FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

# README.md and LICENSE are declared in pyproject.toml; poetry-core fails
# the build without them.
COPY .poetry-version pyproject.toml poetry.lock README.md LICENSE ./
COPY src ./src

# Poetry installs from poetry.lock into the virtualenv, then pip the wheel of
# the project, which Poetry builds with the backend it pins. The `tui` extra
# ships on purpose: without it `qbit-ops tui` fails with a remediation that can
# only suggest uv/pipx/poetry, none of which apply inside a container. The
# image is the whole product.
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1
RUN pip install "poetry==$(cat .poetry-version)" \
    && python -m venv /opt/venv \
    && poetry install --only main --no-root --extras "tui" \
    && poetry build --format wheel \
    && /opt/venv/bin/pip install --no-deps dist/*.whl \
    && /opt/venv/bin/pip uninstall --yes pip


FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS runtime

ARG VERSION="0+unknown"
ARG REVISION="unknown"
ARG CREATED=""

LABEL org.opencontainers.image.title="qbit-ops" \
      org.opencontainers.image.description="A tiny qBittorrent CLI and TUI for people who don't want to nuke their seedbox by accident." \
      org.opencontainers.image.source="https://github.com/LECOQQ/qbit-ops" \
      org.opencontainers.image.url="https://github.com/LECOQQ/qbit-ops" \
      org.opencontainers.image.documentation="https://github.com/LECOQQ/qbit-ops/blob/main/docs/COMMANDS.md" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY --from=builder /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

# Nothing installs at runtime: pip, and the copy ensurepip bundles, are
# only attack surface.
RUN /usr/local/bin/python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.*/ensurepip/_bundled

# Non-root by default. UID/GID 1000 matches the usual first desktop user,
# so a bind-mounted ./data is writable without extra flags in the common
# case; otherwise, pass yours with `docker run --user`.
RUN groupadd --gid 1000 qbitops \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin qbitops \
    && mkdir -p /data \
    && chown 1000:1000 /data

# `/data` is the conventional mount point for files the user hands to or
# takes from qbit-ops. It is also the working directory, so relative
# paths in commands resolve there -- and so a `.env` placed in the mount
# is picked up by qbit-ops's existing cwd lookup, not by a Docker-only
# rule.
VOLUME ["/data"]
WORKDIR /data

USER 1000:1000

ENTRYPOINT ["qbit-ops"]
CMD ["--help"]

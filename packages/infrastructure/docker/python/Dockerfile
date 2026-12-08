# Multi-stage Dockerfile for Python services
# Targets:
#   - dev: Development with hot reload support
#   - prod: Production-optimized slim image
#
# In CI, BASE_IMAGE points to a pre-built fangorn-python-base image containing
# system deps + third-party packages (built from Dockerfile.base). This avoids
# Kaniko re-extracting the large .venv layer on every source change.
#
# Locally, build the base first:
#   make build-python-base
#   make build-python-dev
#
# Stage order matters: Kaniko builds stages sequentially by index regardless
# of --target, so prod-only stages (builder, prod) come before dev to avoid
# wasting time building dev when --target=prod is used in CI.

# =============================================================================
# Base stage — pulls from pre-built deps image
# =============================================================================
ARG BASE_IMAGE=fangorn-python-base:local
# Package sources; build-sources.local.env overrides them (build-from-source.md).
ARG PYTHON_IMAGE=public.ecr.aws/docker/library/python
# checkov:skip=CKV_DOCKER_7:USER is set in the final prod/dev stages (not intermediate build stages)
FROM ${BASE_IMAGE} AS base

# Copy source code (busts cache on code changes, but deps are already installed)
COPY src ./src
COPY packages/roots ./packages/roots

# =============================================================================
# Builder stage for production
# =============================================================================
FROM base AS builder

# Install platform workspace members for production — spark-iceberg has its
# own dedicated image. Use --no-editable so packages are fully installed into
# site-packages as one ``fangorn`` namespace (site-packages/fangorn/<pkg>/); the
# prod stage ships no editable finders. fangorn-heartwood[mcp] is pulled
# transitively by xylem/entmoot/roots; only the cedar executor needs an
# explicit extra. --all-extras would pull fangorn-warden[test]=pytest into the
# runtime image (dev tooling like ruff lives only in the root dev group).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-editable \
    --package fangorn-heartwood --package fangorn-warden --package fangorn-entmoot --package fangorn-xylem --package fangorn-roots-core --package fangorn-roots-geospatial-science \
    --package fangorn-roots-platform --package fangorn-roots-connectors --package fangorn-roots-text --package fangorn-roots-geospatial --package fangorn-roots-mlops \
    --no-dev --extra cedar

# Fail the build, not the first query, when an extension the pool loads is
# missing or was fetched for another DuckDB version or platform.
RUN /app/.venv/bin/python -c "import duckdb, fangorn.heartwood.duckdb.extensions; \
ext = fangorn.heartwood.duckdb.extensions; \
con = duckdb.connect(config=ext.extension_connect_config()); \
[con.load_extension(e) for e in ext.DEFAULT_EXTENSIONS]"

# =============================================================================
# Production target - slim, secure
# =============================================================================
FROM ${PYTHON_IMAGE}:3.13-slim AS prod

WORKDIR /app

# Bust Kaniko layer cache for security patches (same ARG as base image).
ARG SECURITY_PATCH_EPOCH=local
ARG APT_MIRROR=
COPY packages/infrastructure/docker/ca/ /tmp/build-ca/
COPY packages/infrastructure/docker/build-sources.sh /usr/local/bin/build-sources.sh
RUN build-sources.sh && rm -rf /tmp/build-ca /usr/local/bin/build-sources.sh
# No runtime apt packages: shapely and pyproj ship their own GEOS/PROJ in their
# wheels, and the HEALTHCHECK below uses the venv's Python rather than curl.
# kics-scan ignore-line
RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /var/cache/apt/*

# The services run from /app/.venv, which has no pip, so the base image's pip
# is never used.
RUN python -m pip uninstall --yes pip

# Create non-root user for security
RUN groupadd --gid 1000 fangorn \
    && useradd --uid 1000 --gid fangorn --shell /bin/bash --create-home fangorn

# Copy the virtual environment from builder. Service entry points (uvicorn,
# roots-*, etc.) resolve directly via PATH=/app/.venv/bin set below — no need
# to ship ``uv`` into the runtime image.
COPY --from=builder /app/.venv /app/.venv

# Copy source code (only what's needed at runtime)
COPY --from=builder /app/src /app/src
COPY --from=builder /app/packages/roots /app/packages/roots
COPY --from=builder /app/pyproject.toml /app/pyproject.toml

# Copy pre-installed DuckDB extensions from builder
COPY --from=builder /opt/duckdb/extensions /opt/duckdb/extensions

# Set PATH to use virtual environment
ENV PATH="/app/.venv/bin:$PATH"
# /app/src holds the distribution directories (heartwood/, xylem/, ...) and no
# fangorn/ directory, so it contributes no portion to the ``fangorn`` namespace
# and cannot shadow the site-packages install. Its only side effect is that a
# stale pre-rename import (``import heartwood``) resolves to an empty namespace
# package instead of raising ModuleNotFoundError.
ENV PYTHONPATH="/app/src"
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV DUCKDB_EXTENSION_DIR=/opt/duckdb/extensions

# Switch to non-root user
USER fangorn

# Health check placeholder (override in k8s)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=4)"]

# Labels
LABEL org.opencontainers.image.source="https://github.com/fangorn/fangorn"
LABEL org.opencontainers.image.description="Fangorn Platform Service"
# What a source-only rebuild on this image can't change (scripts/rebuild-stamp.sh).
ARG REBUILD_STAMP=
LABEL fangorn.rebuild-stamp="${REBUILD_STAMP}"

EXPOSE 8000

# Default command (override per service)
CMD ["python", "-m", "uvicorn", "--host", "0.0.0.0", "--port", "8000"]

# =============================================================================
# Development target - all deps, hot reload ready
# (Last stage: Kaniko skips this entirely when --target=prod is used in CI)
# =============================================================================
# kics-scan ignore-line
FROM base AS dev

# Install platform workspace members only — spark-iceberg has its own dedicated
# image.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen \
    --package fangorn-heartwood --package fangorn-warden --package fangorn-entmoot --package fangorn-xylem --package fangorn-roots-core --package fangorn-roots-geospatial-science \
    --package fangorn-roots-platform --package fangorn-roots-connectors --package fangorn-roots-text --package fangorn-roots-geospatial --package fangorn-roots-mlops \
    --extra test --all-groups

# The services and the hot reload run from /app/.venv, which has no pip, so the
# base image's pip is never used.
RUN python -m pip uninstall --yes pip

# Put the project venv on PATH so service entry points (uvicorn, roots-*, etc.)
# resolve directly without needing ``uv run``. Matches the prod stage.
#
# Don't set PYTHONPATH=/app/src here: uv installs workspace packages as
# editable (setuptools finder → /app/src/<pkg>/fangorn/<pkg>), which already
# assembles the ``fangorn`` namespace. /app/src has no fangorn/ directory, so
# adding it would not shadow ``fangorn.*``, but it would make each project dir
# (/app/src/<pkg>/, no __init__.py) importable as an empty namespace package —
# a stale ``import heartwood`` would then succeed instead of failing loudly.
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

# Default port (override per service)
EXPOSE 8000

# Default command - services override via helm values
CMD ["uvicorn", "--host", "0.0.0.0", "--port", "8000"]

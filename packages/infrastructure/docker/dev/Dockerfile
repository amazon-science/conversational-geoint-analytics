# =============================================================================
# Fangorn Dev Image
#
# Full development environment for CI and automated pipelines. Ships with:
# Python + uv, Node.js + npm, kubectl, helm, kiro-cli, claude-code, opencode,
# codex, and the entire monorepo dependency tree pre-synced.
#
# Targets:
#   - dev (default): Complete environment with all deps pre-installed
# =============================================================================

# uv comes from the PyPI release the root `uv==` pin names, so Renovate moves
# both on one release-age clock (uv-toolchain group).
# renovate: datasource=pypi depName=uv versioning=pep440
ARG UV_VERSION=0.13.10

# renovate: datasource=docker depName=public.ecr.aws/docker/library/golang
ARG GO_VERSION=1.27.4

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# =============================================================================
# Go tools: kubectl, helm, yq and the OCI registry, built from their release tags
# =============================================================================
# A release binary keeps the Go and the dependencies it was built with, so the
# image scan reports the standard-library and dependency CVEs fixed since. Each
# tool is built here with the current Go instead, and raise-go-deps.sh raises
# the dependencies named in its step to their fixed versions. Each step removes
# its checkout and Go caches, so only /out reaches the dev stage.
FROM public.ecr.aws/docker/library/golang:${GO_VERSION} AS go-tools
ENV GOTOOLCHAIN=local
ENV CGO_ENABLED=0
COPY packages/infrastructure/docker/raise-go-deps.sh /usr/local/bin/raise-go-deps
WORKDIR /src

# renovate: datasource=github-releases depName=kubernetes/kubernetes extractVersion=^v(?<version>.+)$
ARG KUBECTL_VERSION=v1.36.6
RUN git clone --quiet --depth 1 --branch "${KUBECTL_VERSION}" \
       https://github.com/kubernetes/kubernetes kubernetes \
    && cd kubernetes \
    && raise-go-deps golang.org/x/net@v0.62.0 golang.org/x/text@v0.41.0 \
    && make WHAT=cmd/kubectl \
    && install -D _output/bin/kubectl /out/kubectl \
    && cd /src && rm -rf kubernetes && go clean -cache -modcache

# renovate: datasource=github-releases depName=helm/helm extractVersion=^v(?<version>.+)$
ARG HELM_VERSION=v3.22.1
RUN git clone --quiet --depth 1 --branch "${HELM_VERSION}" https://github.com/helm/helm helm \
    && cd helm \
    && raise-go-deps golang.org/x/net@v0.62.0 \
    && make build \
    && install -D bin/helm /out/helm \
    && cd /src && rm -rf helm && go clean -cache -modcache

# yq: the deploy scripts' helm post-renderers and cluster overlay reads use it.
# renovate: datasource=github-releases depName=mikefarah/yq extractVersion=^v(?<version>.+)$
ARG YQ_VERSION=v4.54.1
RUN git clone --quiet --depth 1 --branch "${YQ_VERSION}" https://github.com/mikefarah/yq yq \
    && cd yq \
    && raise-go-deps golang.org/x/net@v0.62.0 \
    && go build -trimpath -ldflags "-s -w" -o /out/yq . \
    && cd /src && rm -rf yq && go clean -cache -modcache

# The OCI distribution registry: install.sh's tests load a bundle into a real one.
# renovate: datasource=github-releases depName=distribution/distribution extractVersion=^v(?<version>.+)$
ARG REGISTRY_VERSION=v3.1.2
RUN git clone --quiet --depth 1 --branch "${REGISTRY_VERSION}" \
       https://github.com/distribution/distribution registry \
    && cd registry \
    && raise-go-deps github.com/go-jose/go-jose/v4@v4.1.6 \
       github.com/klauspost/compress@v1.18.7 golang.org/x/net@v0.62.0 \
    && make bin/registry \
    && install -D bin/registry /out/registry \
    && cd /src && rm -rf registry && go clean -cache -modcache

FROM public.ecr.aws/docker/library/python:3.13-slim AS dev

# --- Non-root user (created early so all installs are owned by fangorn) ---
RUN groupadd -g 1000 fangorn && useradd -u 1000 -g fangorn -m -s /bin/bash fangorn

WORKDIR /app
RUN chown fangorn:fangorn /app

# --- System dependencies (requires root) ---
# kics-scan ignore-line
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    bash \
    curl \
    git \
    gcc \
    make \
    python3-dev \
    libgeos-dev \
    libproj-dev \
    procps \
    jq \
    gettext-base \
    unzip \
    libasound2 \
    && rm -rf /var/lib/apt/lists/*

# Everything runs from /app/.venv, which has no pip, and uv installs into it, so
# the base image's pip is never used.
RUN python -m pip uninstall --yes pip

# --- AWS CLI ---
RUN curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o awscli.zip \
    && unzip -q awscli.zip && ./aws/install && rm -rf aws awscli.zip

# --- kubectl, helm, yq, registry (built in the go-tools stage) ---
COPY --from=go-tools /out/ /usr/local/bin/

# --- Node.js ---
# renovate: datasource=node-version depName=node
ARG NODE_VERSION=24.23.0
# kics-scan ignore-line
RUN NODE_MAJOR="${NODE_VERSION%%.*}" \
    && curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" \
       -o /tmp/nodesource-setup.sh \
    && bash /tmp/nodesource-setup.sh \
    && apt-get install -y --no-install-recommends \
       "nodejs=${NODE_VERSION}-1nodesource1" \
    && test "$(node --version)" = "v${NODE_VERSION}" \
    && rm -f /tmp/nodesource-setup.sh \
    && rm -rf /var/lib/apt/lists/*

# --- npm config for global installs ---
# `npm install -g` and npx never read the project .npmrc, so its
# min-release-age skipped every global tool below and a package published
# seconds earlier could land in the image. Making that same file npm's global
# config applies it to them too.
ENV NPM_CONFIG_GLOBALCONFIG=/etc/npmrc
COPY .npmrc /etc/npmrc

# kics-scan ignore-line
# --- skopeo (container image copy without docker daemon) ---
# kics-scan ignore-line
RUN apt-get update && apt-get install -y --no-install-recommends skopeo \
    && rm -rf /var/lib/apt/lists/*

# --- uv ---
COPY --from=uv /uv /usr/local/bin/uv

# --- DuckDB extensions (unit tests load these; nothing downloads at runtime) ---
# Fetched beforehand by scripts/fetch-build-inputs.sh, like the python image.
ARG TARGETOS
ARG TARGETARCH
COPY packages/infrastructure/docker/build-inputs/${TARGETOS}_${TARGETARCH}/duckdb-extensions/ /opt/duckdb/extensions/
ENV DUCKDB_EXTENSION_DIR=/opt/duckdb/extensions

# kics-scan ignore-line
# --- kiro-cli ---
# Q_INSTALL_GLOBAL makes the installer put every binary its package ships in
# /usr/local/bin itself. The set changes between releases (2.x shipped
# `kiro-cli-chat` and `kiro-cli-term` beside the launcher; 3.x is one
# standalone binary), so naming the files here breaks the build on a release.
# The --version call fails the build if the install left nothing runnable.
RUN curl -fsSL https://cli.kiro.dev/install | Q_INSTALL_GLOBAL=1 bash -s -- --no-modify-path \
    && kiro-cli --version

# kics-scan ignore-line
# --- Claude Code ---
# kics-scan ignore-line
RUN npm install -g @anthropic-ai/claude-code

# --- OpenCode CLI ---
# renovate: datasource=npm depName=opencode-ai
ARG OPENCODE_VERSION=1.19.6
RUN npm install -g "opencode-ai@${OPENCODE_VERSION}"

# --- Codex CLI ---
# renovate: datasource=npm depName=@openai/codex
ARG CODEX_VERSION=0.172.0
RUN npm install -g "@openai/codex@${CODEX_VERSION}"

# --- Playwright system dependencies (root-only apt install) ---
# Browser OS libs must be installed as root. Browser binaries themselves are
# installed later as the fangorn user (see below) so the e2e job — which runs
# as fangorn — does not need `--with-deps` (which would attempt to su to root).
# renovate: datasource=npm depName=@playwright/test
ARG PLAYWRIGHT_VERSION=1.65.1
RUN npx -y "playwright@${PLAYWRIGHT_VERSION}" install-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# --- Git safe.directory ---
# CI runners check out the repo as root (uid 0) into /builds, but the container
# runs as fangorn (uid 1000). Without this, git refuses to operate on a repo
# owned by a different user ("dubious ownership"), breaking pre-commit, etc.
RUN git config --system --add safe.directory '*'

# --- Self-configuring init script ---
# Baked to /etc/fangorn-init.sh and wired via:
#   BASH_ENV (non-interactive shells — GitLab script: steps, docker exec bash -c)
#   /etc/profile.d/ symlink (login shells — kiro-cli, bash -l)
# Detects whether it's running in CI (CI_PROJECT_DIR set and ≠ /app) and auto-
# kics-scan ignore-line
# bridges the checkout to the baked deps: node_modules symlink, @fangorn/* SDK
# kics-scan ignore-line
# re-pointing, and opt-in Python sync. See init.sh header for full docs.
# kics-scan ignore-line
COPY packages/infrastructure/docker/dev/init.sh /etc/fangorn-init.sh
# kics-scan ignore-line
RUN chmod 0644 /etc/fangorn-init.sh \
    # kics-scan ignore-line
    && ln -s /etc/fangorn-init.sh /etc/profile.d/fangorn-init.sh

# kics-scan ignore-line

# kics-scan ignore-line
# =============================================================================
# kics-scan ignore-line
# Switch to non-root user for all remaining operations
# kics-scan ignore-line
# =============================================================================
# kics-scan ignore-line
USER fangorn

# kics-scan ignore-line

# --- Python dependencies (cached until lockfile changes) ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn pyproject.toml uv.lock ./
# kics-scan ignore-line
COPY --chown=fangorn:fangorn src/heartwood/pyproject.toml src/heartwood/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn src/warden/pyproject.toml src/warden/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn src/entmoot/pyproject.toml src/entmoot/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn src/xylem/pyproject.toml src/xylem/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn src/roots/pyproject.toml src/roots/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/roots/platform/pyproject.toml packages/roots/platform/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/roots/connectors/pyproject.toml packages/roots/connectors/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/roots/text/pyproject.toml packages/roots/text/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/roots/geospatial/pyproject.toml packages/roots/geospatial/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/roots/geospatial/science/pyproject.toml packages/roots/geospatial/science/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/roots/mlops/pyproject.toml packages/roots/mlops/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/tests/integration/pyproject.toml packages/tests/integration/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/tests/loadtest/pyproject.toml packages/tests/loadtest/pyproject.toml
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/services/spark-iceberg/pyproject.toml packages/services/spark-iceberg/pyproject.toml

# pyspark is left out: it is only for running the Spark job outside the spark
# image, nothing in this image runs Spark, and its bundled jars carry their own
# vulnerable netty and Jackson. init.sh's CI re-sync leaves it out too.
RUN --mount=type=cache,target=/home/fangorn/.cache/uv,uid=1000,gid=1000 \
    uv sync --frozen --no-install-workspace --all-packages --all-groups \
    --no-install-package pyspark

# --- Node toolchain (cached until package.json changes) ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn package.json .npmrc ./

# npm has one source of truth: packageManager in the root package.json.
# Renovate is pinned in the image it runs from; its annotation lets Renovate
# update itself instead of relying on an untracked `npm install -g renovate`.
USER root
# renovate: datasource=npm depName=renovate
ARG RENOVATE_VERSION=45.4.0
RUN npm install -g "$(node -p 'require("/app/package.json").packageManager')" \
    && npm install -g "renovate@${RENOVATE_VERSION}" \
    && test "npm@$(npm --version)" = \
       "$(node -p 'require("/app/package.json").packageManager')" \
    && renovate --version
USER fangorn

# --- Node dependencies (cached until lockfile changes) ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn package-lock.json ./
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/ui/app/package.json packages/ui/app/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/ui/core/package.json packages/ui/core/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/ui/react/package.json packages/ui/react/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/ui/plugins/package.json packages/ui/plugins/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/infrastructure/aws/package.json packages/infrastructure/aws/
RUN npm ci

# --- Playwright browser binaries (installed as fangorn into ~/.cache) ---
# System deps were already installed as root above; this only fetches the
# kics-scan ignore-line
# Chromium binary, so no `--with-deps` / root escalation is needed at runtime.
# kics-scan ignore-line
RUN npx playwright install chromium

# --- Source code ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn src/ src/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn packages/ packages/

# kics-scan ignore-line

# kics-scan ignore-line
# Install workspace members
RUN --mount=type=cache,target=/home/fangorn/.cache/uv,uid=1000,gid=1000 \
    # kics-scan ignore-line
    uv sync --frozen --all-packages --all-groups --no-install-package pyspark

# kics-scan ignore-line

# kics-scan ignore-line
# --- Pre-commit hooks (cached) ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn .pre-commit-config.yaml ./
RUN uv run pre-commit install-hooks || true

# --- Operational files (Makefile, infra scripts, cluster configs) ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn Makefile ./
# kics-scan ignore-line
COPY --chown=fangorn:fangorn .env.template ./

# --- Agent definitions (kiro-cli + claude-code) ---
# kics-scan ignore-line
COPY --chown=fangorn:fangorn .agents/ .agents/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn .kiro/ .kiro/
# kics-scan ignore-line
COPY --chown=fangorn:fangorn AGENTS.md AGENTS.md
RUN mkdir -p .claude && ln -sfn ../.agents/skills .claude/skills

# --- kiro-cli default config ---
RUN mkdir -p ~/.kiro/settings \
    && echo '{"chat.defaultAgent":"fangorn-dev","mcp.loadedBefore":true}' > ~/.kiro/settings/cli.json

# --- Agent CLI default configs (opencode / codex) ---
# Default to Amazon Bedrock model provider (the OpenAI model hosted on Bedrock)
RUN mkdir -p ~/.config/opencode \
    && echo '{"provider":{"amazon-bedrock":{"options":{"region":"us-east-1"}}},"model":"amazon-bedrock/openai.gpt-5.6-sol"}' > ~/.config/opencode/opencode.json
RUN mkdir -p ~/.codex \
    && printf 'model_provider = "amazon-bedrock"\nmodel = "openai.gpt-5.6-sol"\nmodel_reasoning_effort = "medium"\n' > ~/.codex/config.toml

ENV HOME="/home/fangorn"
ENV PATH="/app/.venv/bin:/usr/local/bin:$PATH"
ENV NODE_PATH="/app/node_modules"
ENV UV_PROJECT_ENVIRONMENT="/app/.venv"
# BASH_ENV is sourced by non-interactive bash (GitLab script: steps, docker exec
# bash -c). Combined with the profile.d symlink installed above, this covers every
# shell type without per-job setup.
ENV BASH_ENV="/etc/fangorn-init.sh"
# Deliberately NOT set: PYTHONPATH=/app/src. uv installs the workspace packages as
# editable (setuptools finder → /app/src/<pkg>/fangorn/<pkg>), which assembles the
# `fangorn` namespace. /app/src has no fangorn/ directory, so it would not shadow
# `fangorn.*`, but each /app/src/<pkg>/ project dir (no __init__.py) would import
# as an empty namespace package: a stale `import heartwood` would succeed instead
# of failing with ModuleNotFoundError.
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

LABEL org.opencontainers.image.description="Fangorn Dev Environment — CI bots and automated pipelines"

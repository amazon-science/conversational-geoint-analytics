# Contributing to Fangorn

This guide covers everything you need to set up your development environment, write code that meets project standards, and submit changes for review.

## Table of Contents

- [How we work](#how-we-work)
- [Prerequisites](#prerequisites)
- [Development environment setup](#development-environment-setup)
- [Development workflow](#development-workflow)
- [Branching and merge requests](#branching-and-merge-requests)
- [Commit conventions](#commit-conventions)
- [Code style](#code-style)
- [Testing](#testing)
- [Project structure](#project-structure)
- [Working with MCP servers](#working-with-mcp-servers)
- [Common tasks](#common-tasks)
- [Troubleshooting](#troubleshooting)

## How we work

### Design first, then implement

The design is the primary artifact, not the code. For any non-trivial change:

1. **Write or update an ADR** in `docs/adrs/` — define the problem, the approach, and the acceptance criteria
2. **Get alignment** from the team before writing code — a design review is faster and cheaper than reworking an implementation
3. **Implement in small, obvious MRs** — once the design is agreed, each MR should be a straightforward step that barely needs review because the reviewer already approved the approach

Skip the design doc for bug fixes, dependency bumps, and changes where the solution is obvious from the issue.

### Agentic development

This team uses AI coding assistants (Claude Code). The codebase is structured to support this:

- **AGENTS.md files** exist at the root and per-component (`src/<component>/AGENTS.md`). These document architecture, critical patterns, and non-obvious conventions. They serve as context for both humans and agents. Keep them accurate — if you discover something wrong, fix it.
- **Claude Code skills** automate common workflows. Use `/commit` for interactive commits, `/preflight` to check cluster health, `/qa` for the staged test pipeline, and `/diagnose` when tests fail.
- **Pre-commit hooks and CI catch mechanical issues.** Don't spend time on formatting or import ordering — the tools handle it.

### Finding and picking up work

Issues use native Work Item Status, iterations, epics, and milestones. Scoped
labels classify the affected component and severity:

- **Component**: `component::entmoot`, `component::xylem`, `component::warden`, `component::roots`, `component::heartwood`, `component::ui`, `component::infra`
- **Severity**: `severity::1` (critical) through `severity::5` (backlog)

Pick work in `Ready to start` from the **Workflow** board, adjusting its
iteration, milestone, and component filters as needed. Assignees identify
ownership; milestones identify release context. If you're
new, start with a `severity::4` or `severity::5` issue in a single component to
build context. Review other people's MRs — it's the fastest way to learn the
system.

## Prerequisites

- **Python 3.13+**
- **uv** — Python package manager ([install](https://astral.sh/uv/install.sh))
- **Node.js 18+** / npm 9+
- **Docker**
- **k3s** — Local Kubernetes (for integration testing and full-stack development)
- **Helm** — Kubernetes package manager
- **Git**

### Verify installation

```bash
python --version    # 3.13+
uv --version
node --version      # 18+
helm version
kubectl version --client
```

## Development environment setup

Install the workspace and the hooks:

```bash
git clone <this repo's clone URL> fangorn
cd fangorn

uv sync --all-packages --all-groups   # ALWAYS both flags — not a bare `uv sync`
npm install
uv run pre-commit install
```

Then bring up the cluster by following
**[Local development](docs/deployment/local-development.md)** — the S3 bucket, the
`.env`, the first-time `make build`, and teardown all live there, in one place, so
this guide doesn't drift from it.

> You don't need the cluster for unit tests or most code changes. Source is
> hot-reloaded; you only rebuild for dependency or Dockerfile changes.

## Development workflow

The project uses a **local k3s cluster** as the primary development environment. Code changes are hot-reloaded into running pods.

### The iteration loop

1. **Understand the issue** — read the design doc if one exists, check the component's AGENTS.md
2. **Edit code** locally
3. **Services auto-reload** — uvicorn detects changes, restarts within seconds
4. **Run unit tests** for fast feedback: `uv run pytest src/<package>/tests/` (a Roots server: `packages/roots/<domain>/tests/`)
5. **Verify against live cluster** — hit endpoints, check logs
6. **Run pre-commit**: `pre-commit run --all-files`
7. **Push and open MR**

### Observing the system

```bash
make status              # Pod status across all namespaces
make watch               # Continuous pod status
make logs-xylem          # Tail specific service logs (xylem, entmoot, warden, etc.)
make shell-xylem         # Shell into a running pod
make restart-xylem       # Restart a deployment
```

### When to rebuild

Hot reload handles source changes. You need to rebuild (`make build && make dev`) only when:

- `pyproject.toml` changes (new dependencies)
- Dockerfile changes
- Adding a new service entry point

## Branching and merge requests

### Branching strategy

We use **short-lived feature branches** off `mainline`. Branches should merge within hours — a day at most. If a branch is living longer than that, the change is too big; split it.

```bash
# Start a new branch
git checkout mainline
git pull origin mainline
git checkout -b <type>/<short-description>

# Examples
git checkout -b feat/add-pdb-templates
git checkout -b fix/timeout-chain-mismatch
git checkout -b refactor/extract-cursor-helpers
```

**Branch naming**: `<type>/<short-description>` where type matches the commit convention (`feat`, `fix`, `refactor`, `test`, `docs`, `chore`).

### Before opening a merge request

Run the full validation suite:

```bash
# Python
uv run ruff check . --fix && uv run ruff format .
uv run pytest src/<changed-packages>/tests/ -x

# TypeScript (if changed)
cd packages/ui/app && npm run lint && npm run test
cd packages/infrastructure/aws && npm run lint && npm test

# All
pre-commit run --all-files
```

If the cluster is running, run the integration test pipeline:

```bash
make canary                                                     # Health checks
uv run pytest packages/tests/integration/components/ -v         # Single-service
uv run pytest packages/tests/integration/capabilities/ -v       # Cross-service
```

### Merge request process

1. Push your branch and open an MR against `mainline`
2. Fill in the MR template — component labels, testing checklist, how to test
3. Ensure CI pipeline passes (lint + unit tests)
4. Request review from the appropriate component owner
5. Address feedback, then merge when approved

### Security scan

The `trivy:scan` CI job scans every first-party image in the release bundle for HIGH and CRITICAL CVEs and publishes the findings to the MR Security widget. That covers the `python`, `predictor`, `ui`, `flink` and `spark` runtime images, the `python`, `ui` and `flink` dev targets, and `fangorn-dev`, the CI and dev-env image. CI builds the dev targets only for the scan. CVEs with no upstream fix are left out automatically. `test_ci_scan_image_coverage.py` fails if the bundle ships an image the scan doesn't cover.

**The gate is on execution, not findings.** The job is **green** whenever every image is scanned and its report is produced, and **red** only when the scanner cannot run or a report cannot be built. Findings do **not** fail the job — a new fixable CVE shows up in the report and the Security widget, but the pipeline stays green.

Fixable findings are driven down by the upgrade process, not by editing this job:

1. **Language dependencies** (`uv.lock` / `package-lock.json`) and the pinned scanner image are bumped by **Renovate**.
2. **Base-image OS packages** are patched by the weekly base-image rebuild (`apt-get upgrade` / `apk upgrade`, cache-busted by `SECURITY_PATCH_EPOCH`).
3. **When the scan surfaces a fixable CVE the source SAST jobs don't catch — typically a transient base-image or dependency version lag — cut a backlog ticket** so the upgrade process closes it. Do not disable or gate the job around it.
4. **When a finding has no fix you can install**, work through these in order, and add an exception only when none of the first three is possible:
   1. Remove the component if the image doesn't need it (the dev images leave out pip and pyspark).
   2. Upgrade it.
   3. Rebuild it from source, or replace it with a build made with a current toolchain (fangorn-dev builds kubectl, helm, yq and the registry this way).
   4. Add an exception to the `trivyignore.yaml` beside the image's Dockerfile, `packages/infrastructure/docker/<image>/trivyignore.yaml`. A dev target shares its prod image's file. Use one entry per CVE id, with `purls` that pin it to the exact package versions reviewed (`pkg:maven/io.netty/netty-handler@4.2.7.Final`), a `statement` saying why steps 1 to 3 can't fix it and why it isn't reachable, and an `expired_at` date that leaves room for the upstream fix, at most six months out. Entries with one cause share a statement and an expiry: the first entry defines them as YAML anchors (`&name`) and the rest reference them (`*name`). When an expiry passes, `test_ci_scan_image_coverage.py` fails until the entry is re-justified or removed. Remove an entry as soon as its fix can be applied.

   The scan reads only the scanned image's own file. Trivy matches an exception by package wherever that package appears, so one file for every image would hide the package in images its reason doesn't describe.

Counts and per-image reports are in the job log and the `trivy/` artifact.

#### Third-party images

The `trivy:scan-third-party` job scans every image in `packages/infrastructure/operator-images.manifest` as the bundle ships it, under the same scanner and policy as `trivy:scan`, and it also gates on execution, not findings. It runs when the manifest, `operator-versions.env` or `packages/infrastructure/docker/third-party/` changes, and on the scheduled pipeline. Its report is the `trivy-third-party/` artifact. For a finding in an upstream image, try these in order:

1. Bump the pin in `operator-versions.env` to a release past the 7-day release age that clears it.
2. Replace the image with one that does the same job without the finding, or stop shipping it if nothing runs it.
3. Rebuild it. Add `packages/infrastructure/docker/third-party/<name>/Dockerfile`, whose last stage is `FROM ${BASE_IMAGE}` (the manifest row's image and tag). The Dockerfile can patch the OS packages, upgrade a Python package, rebuild a Go binary from the release tag the image is built from (with the Go minor that release's `go.mod` declares, not a newer one: a newer Go can change behaviour, as Go 1.27 broke metrics-server's OpenAPI spec), with `docker/raise-go-deps.sh` raising only the modules the scan flags, or swap and drop jars with the Spark image's `maven-jars.sh`, `replace-jars.sh` and `prune-jars.py`. It builds with the repository root as its context, as Fangorn's own images do. bundle.sh, mirror-base-images.sh, `make build-third-party` and CI then build it and ship it under the row's own repository with its ship tag, `<row's tag>-fangorn.<hash>` (`make print-ship-tag IMAGE=<name>`). The hash is over its build inputs, which `rebuild-stamp.sh third-party/<name>` defines; the Dockerfile must declare `ARG SECURITY_PATCH_EPOCH` after its final `FROM`, so the committed epoch in `operator-versions.env` is part of them. So any change to them is a new tag that the deploy rolls out, and a tag is never re-pushed. Run `python3 packages/infrastructure/scripts/sync-derived-versions.py` after the change, because the charts' defaults carry the ship tags of the images they deploy. For an OS-package and base-image refresh of every rebuilt image, bump `SECURITY_PATCH_EPOCH` (the non-blocking `lint:patch-epoch` job warns when it is behind the current patch week).
4. Add an exception to `packages/infrastructure/docker/third-party/<name>/trivyignore.yaml`, which the scan applies to that image alone. The rules are the first-party ones, and the statement says why steps 1 to 3 can't fix it and why it isn't reachable.

### Review expectations

Every MR requires one approver. Reviewers must either **approve** or **request changes** — no middle ground. If it's not ready, say what needs to change. If it's ready, approve and unblock. Indecisive reviews kill velocity.

Automated tools (ruff, eslint, CI) handle mechanical correctness — human review focuses on:

- **Does this match the design?** If there's a design doc, does the implementation follow it?
- **Is this the right place for this change?** Does it respect the component boundaries and DDD layer rules?
- **Does the behavior make sense?** Read the tests — do they verify the right thing?

Keep MRs small and focused. Each MR should do ONE thing. If it's a multi-step feature, stack MRs that each build on the last. A reviewer should be able to understand a single MR in 10 minutes.

## Commit conventions

Use [Conventional Commits](https://www.conventionalcommits.org/) format:

```
<type>(<scope>): <description>
```

### Types

| Type | When to use |
|------|-------------|
| `feat` | New capability or user-facing behavior |
| `fix` | Bug fix |
| `refactor` | Code restructure with no behavior change |
| `test` | Test additions or improvements |
| `docs` | Documentation only |
| `chore` | Build, CI, dependency updates |

### Scope

Scope is the component(s) affected: `heartwood`, `xylem`, `entmoot`, `roots`, `warden`, `ui`, `infra`, `eval`. Use `|` for multiple: `feat(entmoot|roots): ...`.

### Examples

```
feat(xylem): add dataset pagination to list endpoint
fix(entmoot): align timeout chain with downstream services
refactor(heartwood): extract cursor helpers to shared utils
chore(infra): bump envoy gateway to v1.3.0
test(warden): add workspace isolation integration tests
docs(roots): document deployment checklist for new MCP servers
```

### Rules

- Don't mix formatting and logic changes in the same commit
- Don't commit commented-out code
- Don't bypass pre-commit hooks (`--no-verify`)
- Don't commit without tests for changed behavior

## Code style

### Python

**Tooling**: Ruff for linting and formatting (configured in `pyproject.toml`).

```bash
uv run ruff check . --fix    # Lint
uv run ruff format .          # Format
```

**Key rules**:

- Line length: 88 characters
- Indentation: 4 spaces
- String quotes: Double quotes
- Type hints required on all function signatures
- Imports sorted by ruff: stdlib → third-party → local

```python
import os
from typing import Protocol

import boto3
from pydantic import BaseModel

from fangorn.heartwood.models import ToolDefinition
```

Use `TYPE_CHECKING` for type-only imports. No wildcard imports.

### TypeScript

**Tooling**: ESLint v9 with flat config.

```bash
cd packages/ui/app && npm run lint    # UI
cd packages/infrastructure/aws && npm run lint   # CDK
```

**Key rules**:

- Indentation: 2 spaces
- `@typescript-eslint/no-unused-vars` with `_` prefix ignored

### Naming conventions

| Element | Convention | Example |
|---------|-----------|---------|
| Python modules | `snake_case.py` | `gateway_service.py` |
| Python classes | `PascalCase` | `GatewayService` |
| Python functions/variables | `snake_case` | `execute_query` |
| Python constants | `UPPER_SNAKE_CASE` | `MAX_RETRIES` |
| Private members | `_prefix` | `_parse_response` |
| Booleans | Predicate | `is_valid`, `has_features`, `can_retry` |

### Data models

Always use Pydantic `BaseModel` — not dataclasses:

```python
from pydantic import BaseModel, Field


class MyModel(BaseModel):
    """Model description."""

    id: str = Field(description="Unique identifier")
    name: str
    optional_field: str | None = None
```

Use `model_dump()` / `model_validate()`. Use `BaseLoadableSettings` from heartwood for configuration classes.

### Docstrings

Google-style, only where the logic isn't self-evident:

```python
def execute_query(query: str, limit: int = 100) -> list[dict]:
    """Execute a query against the service.

    Args:
        query: The query string to execute
        limit: Maximum number of results to return

    Returns:
        List of result dictionaries

    Raises:
        ValueError: If query is invalid
    """
```

### Coordinate convention

All internal geometry uses **[longitude, latitude]** (GeoJSON standard):

- WKT: `POINT(longitude latitude)`
- Bounding boxes: `[minLon, minLat, maxLon, maxLat]`
- PyProj: Always `always_xy=True`
- Shared utilities: `from fangorn.roots.core.geometry import transform_crs, buffer_meters, validate_coordinates`

Only flip coordinates at external service boundaries (some WFS/WMS expect lat/lon).

## Testing

### Test layers

| Layer | Location | Tools | Cluster needed |
|-------|----------|-------|----------------|
| Python unit tests | `src/<package>/tests/`, `packages/roots/<domain>/tests/` | pytest | No |
| UI unit tests | `packages/ui/app/` | jest | No |
| CDK tests | `packages/infrastructure/aws/test/` | jest + cdk-nag | No |
| Integration tests | `packages/tests/integration/` | pytest | Yes |
| UI E2E tests | `packages/ui/app/tests/` | playwright | Yes |

**Unit tests go in `src/`. Integration tests go in `packages/tests/integration/`. Never put integration tests in `src/`.**

### Running tests

```bash
# Python unit tests
uv run pytest src/heartwood/tests/ -v     # Single package
uv run pytest src/ -v                      # All packages
uv run pytest -n auto                      # Parallel execution

# UI unit tests
cd packages/ui/app && npm run test

# CDK infrastructure tests
cd packages/infrastructure/aws && npm test

# Integration tests (requires running cluster)
make canary                                           # Stage 1: health checks
uv run pytest packages/tests/integration/components/  # Stage 2: single-service
uv run pytest packages/tests/integration/capabilities/ # Stage 3: cross-service
```

### Test markers (integration)

| Marker | Purpose |
|--------|---------|
| `canary` | Fast health checks — gates everything |
| `component` | Single-service tests |
| `capability` | Cross-service workflows |
| `llm` | Requires AWS Bedrock credentials |
| `failure_mode` | Tests error handling paths |

Skip LLM tests when you have no AWS credentials: `-m "not llm"` excludes the `llm`-marked tests. Neither switch is complete on its own — four `llm` files ignore `SKIP_LLM_TESTS`, and `components/entmoot/test_context_offload.py` makes a real Bedrock call while being `component`-marked, so the marker misses it. Use both.

### Writing tests

```python
import pytest


@pytest.fixture
def test_query():
    return create_test_query()


class TestFeatureQuery:
    def test_basic_query(self, test_query):
        result = execute_query(test_query)
        assert result.type == "FeatureCollection"
```

**Rules**:

- Use `@pytest.mark.asyncio` for async tests
- Use `@pytest.mark.parametrize` for parametrized tests
- Define fixtures at top of test file
- **Do NOT create `conftest.py`** (for the existing exceptions, see [Pytest Style in AGENTS.md](AGENTS.md#pytest-style))
- Use `yield` for fixtures needing cleanup
- Tests must be independent — no shared mutable state
- Don't use `unittest.TestCase`, `self.assert*`, or `setUp`/`tearDown`

### Coverage

```bash
uv run pytest --cov=. --cov-report=html
open htmlcov/index.html
```

Coverage floor is 70% (configured in `pyproject.toml`). CI reports coverage on every MR.

## Project structure

Architecture patterns per package, the DDD layer rules, the directory layout, and
the file-organization conventions are documented once in
**[AGENTS.md](AGENTS.md)** (Project Structure and Code Quality Standards). The short version: dependencies flow
inward — `domain/` has no infrastructure imports, and `infrastructure/` implements
domain interfaces.

## Working with MCP servers

### Adding a new MCP server

Use `packages/roots/connectors/fangorn/roots/connectors/opensearch/` as the reference implementation. The full deployment checklist:

1. Create the server package in its domain, `packages/roots/<domain>/fangorn/roots/<domain>/<type>/` (config, client, models, server)
2. Add its entry point, and every distribution it imports, to `packages/roots/<domain>/pyproject.toml`
3. Add unit tests under `packages/roots/<domain>/tests/<type>/`
4. Update Helm chart templates (`packages/infrastructure/helm/fangorn/templates/`)
5. Update gateway routing (`packages/infrastructure/helm/gateway/templates/`)
6. Add local dev values (`packages/infrastructure/clusters/local/values.yaml`)
7. Add integration test fixtures and tests
8. Rebuild Docker image: `make build-python-dev IMPORT_TO_K3S=true`

See `packages/roots/AGENTS.md` for the full checklist.

### Running MCP servers locally (outside cluster)

```bash
uv run roots-geospatial-esri
uv run roots-geospatial-ogc
uv run roots-geospatial-geoprocessing
uv run roots-platform-analytics
```

## Common tasks

### Adding Python dependencies

```bash
uv add package-name                          # Root
uv add --package fangorn-heartwood package-name      # Specific package
uv add --group dev package-name              # Dev dependency
uv sync --all-packages --all-groups          # Sync after changes
```

**CRITICAL**: Always use `uv` — never `pip` or `python` directly.

```bash
# CORRECT
uv run python script.py
uv run pytest

# WRONG — uses system Python, not project venv
python script.py
pytest
```

### Debugging tests

```bash
uv run pytest --pdb              # Drop into debugger on failure
uv run pytest -s                 # Show print statements
uv run pytest -l                 # Show local variables on failure
uv run pytest -vvs --tb=long    # Maximum verbosity
```

### Cluster operations

```bash
make dev               # Start everything (idempotent)
make dev-infra         # Just the local data services (fangorn-data: PostgreSQL, Valkey)
make clean             # Tear down releases (preserves data volumes)
make clean-all         # Full teardown including PVCs and operators
make restart-xylem     # Restart a specific service
make port-forward      # Re-establish port forwarding
```

Every local service runs on an operator (CloudNativePG, Valkey, Keycloak,
OpenTelemetry, Grafana, Fluent), except Tempo; there is no single-container
mode. A cluster created before the `fangorn-dev` chart became `fangorn-data`
needs one `make clean-all && make dev`.

## Troubleshooting

### Python environment issues

```bash
# Reset the virtual environment
rm -rf .venv
uv sync --all-packages --all-groups
```

### Pre-commit hook failures

```bash
# Run hooks manually to see detailed errors
uv run pre-commit run --all-files

# If ruff fails, auto-fix
uv run ruff check . --fix && uv run ruff format .
```

### Cluster pods not starting

```bash
make status                        # Check pod status
kubectl describe pod -n fangorn-platform <pod-name>  # See events
make logs-xylem                    # Check service logs
```

The databases, Valkey, Keycloak and the observability collectors are operator
CRs, so their state is on the CR, not a Deployment:

```bash
kubectl get cluster,valkeycluster -n fangorn-platform     # PostgreSQL, Valkey
kubectl get cluster,keycloak,keycloakrealmimport -n fangorn-auth
kubectl get opentelemetrycollector,grafana,fluentbit -n fangorn-observability
```

### Hot reload not working

1. Check pod is running: `make status`
2. Check mounts: `kubectl describe pod -n fangorn-platform <pod> | grep -A5 Mounts`
3. Check uvicorn logs: `make logs-<service>` — look for "Detected change" messages
4. If new entry point: rebuild with `make build-python-dev IMPORT_TO_K3S=true`

### Port forwarding lost

```bash
make stop-port-forward
make port-forward
```

## Further reading

- [AGENTS.md](AGENTS.md) — Full coding standards, architecture patterns, and conventions
- [Local development guide](docs/deployment/local-development.md)
- [Integration testing guide](packages/tests/integration/AGENTS.md)
- [Infrastructure and Helm guide](packages/infrastructure/AGENTS.md)
- Per-component guides: `src/<component>/AGENTS.md`

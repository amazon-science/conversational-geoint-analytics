# Fangorn

Fangorn is an intelligence analytics ecosystem for geospatial analysis workflows. Analysts perform geospatial intelligence operations using natural language instead of GIS software.

## Core Components

- **Heartwood**: Foundation — config, logging, models, MCP framework, shared DuckDB pool
- **Xylem**: Data transport — catalogue, DuckDB query engine, MCP gateway, analytics
- **Roots**: External integrations (ESRI, OGC, STAC, Location, KServe, MLOps, …) as MCP servers, one package per domain under `packages/roots/<domain>/` (each server's entry point in that domain's `pyproject.toml` `[project.scripts]`); `src/roots` holds only the contracts they share (`fangorn.roots.core`)
- **Entmoot**: Agent orchestration — `CHAT` and `SCRIPT` execution modes
- **Warden**: Authorization — workspace and user management

### Dependency Flow

```
            Heartwood (foundation)
                ↓
            Warden (authorization)
                ↓
    ┌───────────┼───────────┐
    ↓           ↓           ↓
  Xylem       Roots      Entmoot
(gateway) (integrations) (orchestration)
```

Arrows are import dependencies. Entmoot reaches Xylem and Roots over HTTP/MCP, not imports. `fangorn.roots.geospatial.science` has no internal deps; Roots imports it. Roots domain packages import `fangorn.roots.core` (the contracts) and never each other; no platform service imports Roots (import-linter, `src/roots/pyproject.toml`). No circular dependencies. Heartwood has zero internal deps. Domain layers have no infrastructure deps (no DB, HTTP, or cloud clients) but may import heartwood, pydantic, and pure data/geometry libs.

## Local Development (k3s)

All services run together in a **local k3s cluster** — the primary development environment, not optional infrastructure. Workflow: **edit → auto-reload → test → observe → iterate**.

### Setup

```bash
aws s3 mb s3://fangorn-dev-local-${USER}   # dev S3 bucket (real AWS S3)
make setup-env                              # scaffold .env from .env.template
# Edit .env: S3_BUCKET + AWS credentials (or let make aws-secret resolve from IMDS)
make dev                                    # bring up everything (idempotent)
```

`make dev` installs infrastructure operators (Envoy Gateway, cert-manager, KServe, CloudNativePG, the Keycloak Operator, the Valkey Operator, the OpenTelemetry, Grafana and Fluent Operators), then deploys every local service as a custom resource an operator runs — no hand-rolled single-instance services remain except Tempo (the Tempo Operator is a won't-do). The `fangorn-data` chart (`make dev-infra`, `scripts/helm-deploy-data.sh`, local only) holds PostgreSQL (a CloudNativePG `Cluster`, `fangorn-pg`, behind the `fangorn-data-postgresql` Service) and Valkey (a valkey-operator `ValkeyCluster`, `fangorn-valkey` — cluster mode with one shard, so multi-key commands across hash slots fail with CROSSSLOT as on ElastiCache Serverless — behind the `fangorn-data-valkey` Service). `auth` deploys Keycloak (a Keycloak Operator `Keycloak` CR plus the `fangorn` `KeycloakRealmImport` — import never updates an existing realm, so realm edits need `make clean-all` — its database the CNPG `Cluster` `fangorn-auth-pg`); `observability` deploys the OTel collector, Grafana and Fluent Bit as their operators' CRs. Then it deploys all Fangorn services with hot reload, sets up port-forwards, registers servers/datasets, and configures the platform LLM routing policy. The `/local-setup` skill automates a from-scratch bring-up.

Local targets (`make dev`, `clean`, `clean-all`, `dev-*`, `port-forward`, `restart*`, …) and every `MODE=local` script refuse any cluster that is not a local k3s, judged from the cluster itself by `scripts/require-local-k3s.sh` (`+k3s` server version, every node `k3s://`, loopback API server), never by context name; for a k3s on another host opt in with `FANGORN_ALLOW_REMOTE_K3S=true`.

### Routes

Everything is served at `localhost:3000` via Envoy Gateway: `/` (UI), `/xylem`, `/entmoot`, `/warden`, `/mlflow`, `/grafana`. `/roots/<server>` (one route per enabled server) exists only when the gateway sets `roots.exposeDirectRoutes` — off by default everywhere (why: `packages/infrastructure/AGENTS.md`); Xylem reaches roots on in-cluster service URLs, so call tools through the Xylem gateway MCP endpoint under `/xylem`. `/healthz` is only routed when `gateway.hostname` is set and Envoy is a LoadBalancer, so it does **not** exist locally.

Infrastructure (via `make port-forward`): PostgreSQL on `localhost:5432`, Keycloak on `localhost:8080`.

### Observing

`make status` / `make watch` (pod status), `make logs`, and the per-service `make logs-<svc>` / `shell-<svc>` / `restart-<svc>` targets.

### Hot Reload

- **Python**: source dirs mounted via `hostPath`; uvicorn `--reload` watches `/app/src/heartwood`, `/app/src/<service>`, and (xylem, entmoot) its first-party deps — per-service `--reload-dir` lists in `packages/infrastructure/clusters/local/values.yaml`. Heartwood changes reload ALL dependent services.
- **UI**: Next.js dev server (Turbopack) in the pod with HMR.
- **Rebuild only** for dependency changes (`pyproject.toml`) or Dockerfile changes: `make build` then `make dev`.
- Plain pod restarts bypass Helm hooks — after pulling schema changes, run `make db-migrate` to apply pending migrations (the db-init Helm hook, in an in-place upgrade that rolls only the pods the pulled chart renders differently).

### Lifecycle

`make redeploy` = clean + dev. `make clean` tears down releases but **preserves data volumes** (the CNPG Clusters and the ValkeyCluster are `helm.sh/resource-policy: keep`); `make clean-all` also removes them and their PVCs, the operators and their CRDs, and the gateway. `make mlops-cleanup` deletes stale training jobs / predictor endpoints. A checkout that still has the old `fangorn-dev` release (from before the chart became `fangorn-data`) needs one `make clean-all && make dev`: the release that owns the Cluster, the ValkeyCluster and their Secrets changed, and the alias Services were renamed (`fangorn-data-postgresql`, `fangorn-data-valkey`), so local data does not carry over.

### AWS Credentials

When Bedrock/S3 calls fail with `ExpiredTokenException`: refresh the source (e.g. `aws sso login`), then `make refresh-creds` — it prompts for a source, validates it live (`sts get-caller-identity`), updates the `aws-credentials` secret in the platform, mlops, and infrastructure namespaces and KServe's ClusterStorageContainer, saves its keys to `.env` (for `imds` it clears them), and runs `kubectl rollout restart` on every Deployment labelled `app.kubernetes.io/instance=fangorn` in those three namespaces (the platform services, and mlflow in mlops).

Non-interactive: `make refresh-creds SOURCE=<profile|env|imds>`. `make dev` uses `make aws-secret` (reuses `.env` keys unless STS rejects them, else IMDS, without prompting). Single resolver: `packages/infrastructure/scripts/resolve-aws-creds.sh`; it never falls back to a `default` profile. On EC2, `SOURCE=imds` leaves pods no keys to expire: see `docs/deployment/local-development.md#aws-credentials-on-an-ec2-host`.

On an EC2 host whose instance role lacks Bedrock, use `SOURCE=<your-cli-profile>` (its keys expire with the session); see `docs/deployment/local-development.md#aws-credentials-on-an-ec2-host`.

## Infrastructure Deployment

Deploys are imperative — CDK for AWS resources, then scripts install operators and `helm upgrade` the platform. No GitOps controller.

```
CDK → SSM parameters → clusters/{env}/ → ECR → install-operators.sh + helm-deploy-*.sh → Pods
```

- **CDK** (`packages/infrastructure/aws/`): EKS, RDS, S3, Cognito, IAM roles + Pod Identity, EIPs, ACM certs; outputs SSM parameters
- **Config resolution**: `values-generator.ts` (`aws/lib/outputs/`) resolves `config/deployments/<env>.yaml` and emits the env-var contract (`--env-contract`) and CDK context (`--cdk-context`) — two modes, no drift detection
- **Helm**: single `fangorn` chart for all platform services; extra charts for `auth`, `gateway`, `observability`, and the local-only `fangorn-data`
- AWS entry points: `make bootstrap-env TARGET=<env>` (new account), `make deploy-aws TARGET=<env>` (redeploy)

### Namespaces

`fangorn-infrastructure` (ESO, external-dns, KServe controller, cert-manager, metrics-server, OpenTelemetry Operator, Grafana Operator, Fluent Operator, Flink/Spark operators, CloudNativePG operator — local, and on AWS only with the in-cluster Keycloak; Valkey Operator — local only), `fangorn-gateway` (Envoy Gateway + HTTPRoutes), `fangorn-auth` (Keycloak Operator, Keycloak CR + its PostgreSQL — a CloudNativePG Cluster), `fangorn-mlops` (MLflow, InferenceServices, training Jobs), `fangorn-platform` (all app services; locally also the fangorn-data release — PostgreSQL, a CloudNativePG Cluster, and Valkey, a ValkeyCluster; on AWS Aurora and ElastiCache instead), `fangorn-observability` (OpenTelemetryCollector CR `otel` → `otel-collector`: core locally, ADOT on AWS; Tempo; Grafana CR `grafana` + GrafanaDatasource CRs → `grafana-service`; FluentBit CR fangorn-fluent-bit + Cluster* pipeline CRs → the log DaemonSet: CloudWatch Logs on AWS, the `otel-collector` locally).

### Principles

- Consolidated Pod Identity roles (platform, predictor, eso, dns, observability), not per-service. Under IAM database auth a sixth, `db-init`, holds the master-user `rds-db:connect` so no app pod can act as the database superuser
- Only auth credentials use ExternalSecrets — all other config via values files. No component authenticates to Postgres with a password under IAM database auth (review/integ): pods mint per-connection IAM tokens against the RDS Proxy (service DSNs, the Iceberg catalog and MLflow alike), db-init logs in to the cluster as the master user with a token, and CI does the same for its sweeps. The master user has no password either: the cluster sets `MasterUserAuthenticationType=iam-db-auth`, so Aurora makes it an `rds_iam` member and stores no credential, and db-init has no Secrets Manager access
- Naming: `fangorn-{env}-{resource}`
- Where edge TLS terminates is one config choice (`edge.tls`): the NLB with an ACM
  cert, or the Envoy proxy with an in-cluster secret. Every TLS-terminating
  environment serves 443, with or without a hostname. See `docs/deployment/edge-tls.md`

See `packages/infrastructure/AGENTS.md` for full deployment details, troubleshooting, and values file reference.

## Python Environment

CRITICAL: Always use `uv` — never bare `python`/`pytest` (they use system Python, not the project venv).

ALWAYS sync with `uv sync --all-packages --all-groups` — not plain `uv sync`.

Lint/format: `uv run ruff check . --fix && uv run ruff format .`.

## TypeScript Environment

npm workspaces: `packages/ui/app` (`chat-workbench-ui` — Next.js, Tailwind, jest, playwright), `packages/ui/core` (`@fangorn/core` — framework-agnostic SDK, vitest), `packages/ui/react` (`@fangorn/react` — `FangornProvider`, `useFangorn`), `packages/ui/plugins` (`@fangorn/plugins` — plugin/operator registries), `packages/infrastructure/aws` (`@fangorn/aws-infrastructure` — CDK, jest + cdk-nag).

- `@fangorn/core` types are generated: `make codegen-types` regenerates them from Pydantic via OpenAPI — do not hand-edit.
- `packages/services/` (`spark-iceberg`) holds Python services — matched by the workspace glob but with no package.json.
- Root `npm run lint | build | test` fans out to every workspace.
- ESLint v10 flat config in all five workspaces; `@typescript-eslint/no-unused-vars` ignores `_`-prefixed names. Pre-commit runs both lints.

### UI SSE Events and Notifications

SSE from `entmoot.streamExecutionEvents()` delivers `StreamingEvent`s; `handleStreamingEvent()` dispatches to handlers named `on<EventType>Event` (auto-discovered); `routeToAppContext()` creates app-wide notifications.

Alerts are **declared, not evaluated**: a running script states its own verdict via the sandbox `alerts` namespace; Entmoot records it. No alerts server, no condition DSL.

To add a notification source: export `on<YourEventType>Event` from `packages/ui/app/lib/store/message/message-handlers.ts` and push `{ id, eventType, message, timestamp, read: false }` to `state.notifications`; `components/header/notification-bell.tsx` renders it. `Notification` lives in `message-types.ts`; selectors in `selectors.ts`.

## Project Structure

### Architecture Patterns

| Pattern | Use for | Examples |
|---------|---------|----------|
| Flat/capability | Shared libraries | Heartwood |
| Ports & adapters | External API connectors | Roots |
| DDD | Applications with domain logic | Xylem, Entmoot |

### DDD Layer Rules

| Layer | Purpose | Dependencies |
|-------|---------|--------------|
| `domain/` | Pure business logic | No infrastructure (heartwood, pydantic, pure libs OK) |
| `application/` | Orchestrates domain use cases | Domain |
| `infrastructure/` | External integrations | Domain, external libs |
| `api/` | HTTP, MCP interfaces | Application, infrastructure |

Dependencies flow inward only. Domain has no infrastructure dependencies; infrastructure implements domain interfaces.

### Directory Layout

- Every first-party Python package lives under one PEP 420 namespace, `fangorn` (`docs/adrs/2026/q4/fangorn-namespace-packages.md`): each distribution directory keeps its own `fangorn/…` tree (`src/xylem/fangorn/xylem/`), and namespace levels (`fangorn/`, `fangorn/roots/`, `fangorn/roots/<domain>/`) have no `__init__.py`. Distribution names are `fangorn-<name>` (`fangorn-xylem`, `fangorn-roots-mlops`)
- `src/` — Python (uv) workspace packages: `heartwood` (`fangorn.heartwood`, flat shared library), `xylem` (`fangorn.xylem`, DDD), `entmoot` (`fangorn.entmoot`, DDD), `roots` (`fangorn.roots.core`, contracts the Roots domains share), `warden` (`fangorn.warden`)
- `packages/roots/` — Roots servers, one uv package per domain (ports & adapters): `platform/` (`fangorn.roots.platform`: analytics, artifacts), `connectors/` (`fangorn.roots.connectors`: openapi, opensearch), `text/` (`fangorn.roots.text`), `geospatial/` (`fangorn.roots.geospatial`, plus `geospatial/science/` — `fangorn.roots.geospatial.science`, pure spatial/statistical functions), `mlops/` (`fangorn.roots.mlops`); a server is `fangorn.roots.<domain>.<server>` — see `docs/adrs/2026/q4/roots-domain-packages.md`
- `packages/tests/` — `integration/`, `migrations/`, `architecture/` (static checks), `docs/` (doc↔code accuracy), `loadtest/`, `eval/`
- `packages/infrastructure/` — `aws/` (CDK), `helm/`, `clusters/`, `scripts/`, `docker/`
- `packages/ui/` — `app/`, `core/`, `react/`, `plugins/`; `packages/services/` — Python Flink/Spark services; `packages/sbom-generator/` — CycloneDX SBOM generator; `packages/demos/` — demo datasets and feed scripts
- `docs/` (mkdocs); `.agents/skills/` (slash-command skills, symlinked to `.claude/skills` by `make setup-claude`)

## Code Quality Standards

- Line length: 88 chars. Indentation: 4 spaces. Double quotes.
- Type hints required for all function signatures.
- Imports sorted by ruff (stdlib → third-party → local); no wildcard imports; `TYPE_CHECKING` for type-only imports.
- Docstrings: Google style (`Args:` / `Returns:` / `Raises:`).
- Naming: modules `snake_case.py`, classes `PascalCase`, functions/variables `snake_case`, constants `UPPER_SNAKE_CASE`, private `_prefix`, booleans as predicates (`is_valid`, `has_features`).
- One class per file (exception: closely related small models). Module order: docstring → imports → constants → types → classes → functions.
- `__init__.py` exposes public APIs with explicit `__all__`.
- No import aliases for first-party symbols (enforced by `packages/tests/architecture/`).

## Data Models

Always Pydantic `BaseModel` — never dataclasses. Use `model_dump()` / `model_validate()`. Migrate existing dataclass models when modified.

Configuration classes extend `BaseLoadableSettings` from `fangorn.heartwood.config.base`.

## Configuration Management

- Priority: env vars → `.env` file → constructor args → defaults.
- Pattern: `<COMPONENT>_<SUBCOMPONENT>_<SETTING>` (e.g., `XYLEM_DUCKDB_POOL_SIZE`).
- Prefixes: `XYLEM_*`, `ROOTS_*`, `ENTMOOT_*`, `WARDEN_*`, `FANGORN_*` (cross-cutting, e.g. `FANGORN_TIMEOUT_*`).
- Secrets: always `SecretStr`; never log secrets; use `hide_input_in_errors=True`.

## Coordinate Order Convention

All internal geometry uses **[longitude, latitude]** (X, Y) order — the GeoJSON standard.

- WKT: `POINT(longitude latitude)`; coordinate arrays `[longitude, latitude]`; bboxes `[minLon, minLat, maxLon, maxLat]`
- PyProj: always `always_xy=True`
- Shared utilities: `from fangorn.roots.core.geometry import transform_crs, buffer_meters, validate_coordinates`

**External service boundaries**: some WFS/WMS services expect [lat, lon]. Flip coordinates **only at the request boundary** — never in shared utilities or internal processing.

## Testing Strategy

### Test Layers

| Layer | Location | Cluster needed |
|-------|----------|----------------|
| Python unit tests | `src/<package>/tests/`, `packages/roots/<domain>/tests/` | No |
| Migration SQL tests | `packages/tests/migrations/` (live PostgreSQL) | No |
| UI unit tests | `packages/ui/app/__tests__/` (jest/jsdom) | No |
| CDK infrastructure tests | `packages/infrastructure/aws/test/` (jest + cdk-nag) | No |
| Doc accuracy tests | `packages/tests/docs/` (links, anchors, doc↔code facts) | No |
| Integration tests | `packages/tests/integration/` | Yes |
| UI E2E tests | `packages/ui/app/tests/` (playwright) | Yes |
| Evals | `packages/tests/eval/` (LLM-as-judge) | Yes |

### Placement Rules

- **NEVER put integration tests in `src/` or `packages/roots/`.** Unit tests live beside their package (`src/<package>/tests/`, `packages/roots/<domain>/tests/`), integration tests in `packages/tests/integration/`.
- `make unit` must never depend on a running service.
- **Unit tests never need a database.** Cover our SQL with fakes of the asyncpg pool/connection: assert the SQL text, bound parameters, transaction use, and how result rows are mapped. Behaviour that is genuinely the database's (SQL semantics, constraints, ordering and ties, `ON CONFLICT` races, locking, collation, query plans, codec round trips through the real driver) is validated by `packages/tests/integration/` against a deployed cluster — if no integration test covers it, name it as a known gap rather than adding a database to unit tests.
- SQL migrations keep their own suite: rewrite SQL is tested in `packages/tests/migrations/` (the `migrations:sql` CI job, which has its own PostgreSQL service). Every test there builds its database with `dbmate_harness.py` (init bootstrap + `dbmate up`, optionally `up_to` a version to seed legacy rows); test files never `CREATE SCHEMA/ROLE/TABLE`.

### Test Guards

Static checks that fail the MR, not the reviewer's attention:

- **Every route has a test call site.** `src/<service>/tests/api/test_route_call_sites.py` (Warden, Xylem, Entmoot) pins routes no unit or integration test calls to a baseline that only shrinks — a new route needs a test, and a baseline entry that gains one must be deleted.
- **Every test runs.** `packages/tests/architecture/test_tests_run.py` fails on a test directory no CI job names, test functions outside `test_*.py`, shadowed duplicate test names, `Test*` classes with `__init__`, and `skipif` on an env var no CI job sets.
- **Every change declares its scope.** `src/<service>/tests/api/test_mutating_routes_declare_a_scope.py` (Warden, Xylem, Entmoot) fails on a POST, PUT, PATCH or DELETE route with no scope gate outside a short reviewed set, and `src/xylem/tests/mcp/test_mutating_tools_declare_a_scope.py` does the same for the MCP mounts' tools. The rule is in `src/warden/AGENTS.md` ("Roles and Scopes").
- **Eval ground truth names real tools.** `packages/tests/architecture/test_eval_expected_tools.py` resolves every `expected_tools` entry in the curated datasets against the tools declared in code.

### Commands

`make unit` (each job of CI's unit stage as its own `unit-<job>` target, run as CI runs it: Python, UI and CDK, less the migration SQL tests and the operator-chart pull; `make -k -j4 unit` runs them side by side and reports every failing suite), `make canary` (quick live-cluster health checks), `make integ` (canary, then UI playwright + `packages/tests/integration/`), `make visual` (`@visual` playwright tests), `make fuzz` (UI fuzz, `FUZZ_SEED`/`FUZZ_ACTIONS`). CDK `npm test` runs cdk-nag against AWS Solutions + NIST 800-53 R5.

`make integ` and `make visual` need `make port-forward` running.

### Integration Test Pipeline

Staged against the live k3s cluster; each stage gates the next: `canary` → `component` → `capability` (directories `canary/`, `components/`, `capabilities/`). Additional markers: `static` (static repo checks, no cluster, run in unit CI), `llm` (requires AWS Bedrock credentials — `SKIP_LLM_TESTS=true` and `-m "not llm"` to skip), `failure_mode` (error-handling paths).

### Evaluation Framework

`packages/tests/eval/harness/` is the unified eval harness: YAML datasets (`datasets/*.yaml`), multi-model, multi-mode, LLM-as-judge (5 dimensions), MLflow logging, k8s Job runner, OTEL traces. Prefer `make eval TARGET=<env> DATASET=benchmark MODEL=opus-4.5 MODE=chat` (k8s job — no cred expiry) over running locally. See `packages/tests/eval/harness/README.md` for the full CLI; the `/eval` skill runs sweeps and baseline comparisons.

> **Keep eval ground truth in sync with code and tool changes.** Datasets in
> `packages/tests/eval/datasets/*.yaml` (notably `golden.yaml` for chat,
> `automl.yaml` for capability builds) encode ground truth — `expected_tools`,
> `expected_output_keywords`, `expected_trajectory`, `ground_truth`. Evals only
> run against a live cluster, so unit CI cannot catch a stale expectation — it
> silently mis-scores. When you rename/remove/re-signature a tool, change the
> `automl` or `model-building` skill's workflow stages or the build verbs
> (`automl.submit`/`builds.status` and the build result's fields, mirrored in the
> `AutomlScorer` step markers), or change reachable data/capabilities, update the matching
> dataset expectations in the same change (and add a golden scenario for any new
> capability). Nothing checks this automatically — the author owns ground truth.

### Pytest Style

- Fixtures at top of test file. Group tests in plain classes; assert with bare `assert`.
- **DO NOT create conftest.py** — the few existing ones (`packages/tests/integration/`, `packages/infrastructure/helm/tests/`, some heartwood/xylem subsuites) are exceptions, not precedent.
- Use `yield` fixtures for cleanup. Tests must be independent — no shared mutable state.
- No `unittest.TestCase`, `self.assert*`, or `setUp`/`tearDown`.
- `@pytest.mark.asyncio` for async tests; `@pytest.mark.parametrize` for parametrization.

## Observability

OpenTelemetry for tracing, Loguru for structured logging.

- The collector is the OpenTelemetryCollector CR `otel` (helm/observability), run by the OpenTelemetry Operator as `otel-collector` — the Service every `otelEndpoint` names, so keep the CR's name. Core → Tempo locally; ADOT → X-Ray + CloudWatch EMF on AWS.
- Grafana is the Grafana CR `grafana` with one GrafanaDatasource CR per datasource (Tempo, the default; X-Ray and CloudWatch on AWS), run by the Grafana Operator as `grafana-service` — the `/grafana` route's backend, so keep the CR's name. Stateless; the admin login is the operator-generated Secret `grafana-admin-credentials`.
- Logs: Fluent Bit is the FluentBit CR `fangorn-fluent-bit` with Cluster* pipeline CRs (tail `fangorn-*` container logs → kubernetes metadata → CloudWatch Logs `/fangorn/<env>/platform` on AWS, OTLP to `otel-collector` locally, visible in its log via the `debug` exporter), run by the Fluent Operator as a DaemonSet. The operator names the DaemonSet's ServiceAccount after the CR and owns it (deleting the CR deletes it), so the CR must never be named after a shared ServiceAccount such as `fangorn-observability`; `fangorn-fluent-bit` has its own Pod Identity association (`SERVICE_ACCOUNTS.fluentBit`).

- Configure tracing **before** the app starts; shut down **last** via `AsyncExitStack` LIFO (`stack.callback(shutdown_tracing)` registered first).
- Call `configure_tracing()` and `instrument_http_clients()` in `create_app()` or `main()`.
- MCP tool spans: `trace_mcp_call("server", "tool", workspace_id=ws_id)`.
- Logs include `trace_id`/`span_id` for cross-service correlation.
- Span attributes: `fangorn.execution_id` (links to audit log), `fangorn.workspace_id` (data isolation boundary), `mcp.server`, `mcp.tool`.

## Development Workflow

Before starting: `uv sync --all-packages --all-groups`, `pre-commit install`, branch off mainline.

Before presenting work as complete: ruff check/format, `npm run lint` in changed TypeScript packages, `uv run pytest src/<changed-packages>/tests/ -x`, `npm run test` in changed TypeScript packages, `pre-commit run --all-files`.

If the k3s cluster is running, use `/qa` for the staged integration pipeline. Use `/preflight` first if cluster state is uncertain; `/diagnose` to classify failures as INFRA/CODE/TEST/FLAKY/CONFIG.

### Commit Rules

- Conventional commits: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`.
- Don't commit without tests. Don't bypass pre-commit hooks. Don't commit commented-out code. Don't mix formatting and logic changes.

## Skills

Slash-command skills live in `.agents/skills/` — one directory per skill, each with a `SKILL.md` whose frontmatter `description` is the source of truth for what it does (`ls .agents/skills` for the full set). Typical flow: implement + unit tests → `/preflight` (cluster health) → `/qa` (staged pipeline with auto-diagnosis and fix loops) → `/diagnose` (classify integration failures) if failures persist; `/commit`, `/eval` and `/local-setup` cover the rest.

`make setup-claude` symlinks `.agents/skills` to `.claude/skills`, copies `.agents/mcp/mcp.json` to `.mcp.json`, and creates `CLAUDE.md → AGENTS.md` symlinks beside every AGENTS.md. `make setup-codex` symlinks `.agents/mcp/codex.toml` as `.codex/config.toml` (Codex reads AGENTS.md and `.agents/skills` natively).

`.kiro/settings/cli.json` is the committed **project-level** kiro-cli config; `toolSearch.*` gates deferred tool loading (enable it, and the `minPct`/`minTokens` thresholds above which tool schemas are fetched on demand rather than all upfront). It supplements the **user-level** `~/.kiro/settings/cli.json` that the dev image (`packages/infrastructure/docker/dev/Dockerfile`) writes with different keys (`chat.defaultAgent`, `mcp.loadedBefore`) — different keys, so they layer rather than shadow.

## Nested Agent Guidance

This file covers the whole repo. Directory-scoped guidance lives alongside the code and takes precedence there:

| File | Scope |
|------|-------|
| `src/xylem/AGENTS.md` | Xylem — catalogue, query engine, MCP gateway |
| `src/entmoot/AGENTS.md` | Entmoot — agent orchestration, execution modes, sandbox |
| `packages/roots/AGENTS.md` | Roots — domain packages and the servers in them |
| `src/roots/AGENTS.md` | Roots contracts — what the domain packages share |
| `src/warden/AGENTS.md` | Warden — authorization, workspaces, users |
| `packages/infrastructure/AGENTS.md` | Deployment, Helm values, CDK, troubleshooting |
| `packages/tests/integration/AGENTS.md` | Integration test conventions and fixtures |
| `packages/ui/app/tests/AGENTS.md` | Playwright E2E conventions |
| `packages/tests/eval/harness/auditor/AGENTS.md` | Eval auditor |

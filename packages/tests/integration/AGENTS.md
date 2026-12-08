---
name: integration-tests-guide
description: Integration test standards — real services only, no mocks or fakes.
---
# Integration Test Standards

Tests here exercise components together against a live cluster. No mocks, no fakes.

## The Prime Directive: green must mean "it works"

A passing run must justify the bet "the app works for a user." Two ways that
promise breaks. **Green-but-skipped**: a component DISABLED in `components.yaml`
may skip, but one that is ENABLED and unreachable must **FAIL** — `require_*`
fixtures enforce that, and never reintroduce `pytest.skip` for an unreachable
*enabled* service; `conftest.py` additionally fails the session when tests were
collected but none ran. **Green-but-anemic**: a test asserting only "a response
came back" passes on wrong results, so assert the value/outcome, never the shape.
Weakening an assertion or adding a skip to make a test pass re-opens one of these
holes — diagnose the real cause instead.

## Layout

`canary/` → `components/` (single-service) → `capabilities/` (cross-service), plus
`templates/` (script / plans-as-code suite), `fixtures/`, and root `static` tests.
Flow tests live in `packages/tests/eval/`, whose judged quality checks are not a
per-run gate. Two conftest files exist and only two: the root one and
`templates/conftest.py`; everything else defines fixtures in the test module or in
`fixtures/` — `services.py` (URLs, health, `require_*`), `_health.py`,
`clients.py`, `auth.py`, `auth_provider.py`, `components.py`, `data.py`, `mcp.py`,
`resources.py`, `scripts.py` (save, run and poll saved scripts over REST, plus
`script_sweeper` / `alert_sweeper`), `registry.py` (a test-owned copy of a live
MCP server, the only way a registry row gets tools), `llm_judge.py` (`assert_llm`),
`_narrate.py` (the `-s` narration), `steps.py` (`timed_step`, names the call that
timed out), `_cluster.py` (`run` / `kubectl_json` for kubectl and
helm, through `require_reachable`). Root-level helpers: `auth.py` (Keycloak tokens),
`build_helpers_capability.py` (drive a capability build through chat),
`seed_data_capabilities.py` (shared capability-build dataset). A new shared
fixture must also be re-exported from `conftest.py`; an unexported fixture is
invisible to tests.

## Markers

Registered in `packages/tests/integration/pyproject.toml` (**not** the root
`pyproject.toml`, which registers only `slow`/`integration`/`llm`); `addopts` sets
`--strict-markers`, so an unregistered marker is a collection error.
Suite markers gate in order: `canary` → `component` → `capability`; `static` is
repo-only (CI wiring, helm, AST — no cluster, no auth) and runs in unit CI. Every
test needs one of those four — every CI leg filters on one, so an unmarked test
runs nowhere; `components/infrastructure/test_ci_selection.py` fails the build
when a test is selected by no CI job. Cross-cutting markers: `llm`,
`failure_mode`, `slow` (>30s), `destructive`, `requires_keycloak`, the
`requires_<service>` family, and `nightly` — run by a scheduled `CAPABILITY_SOAK=1` soak, with no `--reruns`;
every verify leg that would otherwise select one excludes it with
`and not nightly`.
`asyncio_mode = "auto"` — async tests need no `pytest.mark.asyncio`.
`xfail_strict = true` — an xpass turns the run red; explicit `strict=False` is
banned. Default per-test timeout is 120s; override with `@pytest.mark.timeout(...)`.

## Configuration

Gateway/Keycloak URLs and Keycloak client config come from `FANGORN_*` /
`KEYCLOAK_*` env vars with local defaults. The behaviour-surprising ones:

| Variable | Effect |
|----------|--------|
| `COGNITO_TEST_CLIENTS` | Set ⇒ Cognito environment; `auth_provider` issues Cognito tokens and `requires_keycloak` tests skip |
| `S3_BUCKET` (local `.env`) / `TARGET` (CI) | Resolves the Xylem bucket; neither set ⇒ hard error |
| `SKIP_LLM_TESTS` | Honoured by explicit `skipif`s — not by the `llm` marker |
| `FANGORN_SESSION_COOKIE_SECRET` | The UI's `JWT_SECRET`, which `sign_session_cookie` signs session cookies with. Unset ⇒ read from the Warden pod (`WARDEN_SESSION_COOKIE_SECRET`) by a read-only `kubectl exec`; no kubectl/cluster/exec permission skips, a reachable Warden without it fails |
| `FANGORN_ALLOW_MISSING` | Local-dev only: downgrades `require_*` failures to skips. CI must never set it |
| `FANGORN_ALLOW_ALL_SKIP` | Suppresses the all-skipped session guard for an intentionally narrow run |
| `FANGORN_DEPLOYMENT_PREFIX` | Deployment-name prefix (default `fangorn`) the ESRI/OGC upstream probe execs into: `deploy/<prefix>-esri-server-N` or `-ogc-server-<name>` in `FANGORN_PLATFORM_NAMESPACE` |
| `FANGORN_ROOTS_DIRECT_ROUTES` | `true` ⇒ the cluster was deployed with the gateway's `roots.exposeDirectRoutes`: the "no `/roots/*` route" test skips. Unset everywhere by default |

## Running

`make dev` brings up the cluster (including `make port-forward`); `make canary`
and `make integ` run the suites. Ad hoc:
`uv run pytest packages/tests/integration/<dir>/ -m "<marker>"` (`-m static` needs
no cluster). `testpaths` covers only `canary`, `components`, `capabilities`;
`templates/`, `fixtures/`, and the root static tests need an explicit path or a
bare-directory invocation. `-s` surfaces `assert_llm` narration.

## CI selection

Select tests by path and marker: `pytest <TEST_PATH> -m "<MARKER>"`; `static`
tests need no cluster, and `nightly` tests run only in the scheduled soak.

**Pod logs of a failed leg.** A failed verify job publishes a `verify-logs/`
artifact (kept 7 days): `verify-logs/<component>/<pod>.log` for entmoot,
entmoot-worker, xylem and every roots connector (`roots-*`, `roots-geospatial-esri-*`,
`roots-geospatial-ogc-*`), plus `<pod>.previous.log` after a restart. Current-run logs
start at the job's start (`LOG_SINCE`); `<pod>.previous.log` holds the whole
crashed run. Each container keeps its newest 20k lines
(`LOG_TAIL`). The env is shared by every leg, so search by `execution_id` or
`tool_call_id`. In a test that makes several gateway calls, wrap each in
`timed_step(step, server=..., tool=...)` (`fixtures/steps.py`) so a timeout
names the stalled call and its elapsed time — then look in that server's and
xylem's logs.

## Test intent and fixtures

One intent per test — success or failure mode. Assert during fixture setup so a
broken dependency fails fast; clean up after `yield`. Use the existing multi-user
fixtures for isolation and role matrices (`ws1_*`, `ws2_*`,
`isolated_workspace_id`, `admin_*`, `role_member_*`, `role_viewer_*`,
`new_user_token`) rather than redefining them.

Call `auth_provider.get_token()` where the token is used, or take the
function-scoped `auth_token` fixture. Don't capture a token in a module- or
session-scoped fixture: the provider renews tokens before they expire, and a
captured one outlives that renewal on a long run.

### Component gating: skip vs FAIL
`require_*` fixtures skip only when a component is DISABLED in `components.yaml`
(naming the file); an ENABLED-but-unreachable component fails via
`require_reachable`. Core services are always required; MLOps-gated components
skip before the health probe when the MLOps feature is off. `fixtures/services.py`
and `fixtures/components.py` hold the exact set, and
[`components.yaml`](../../infrastructure/config/components.yaml) the schema and
consumer contract. `require_reachable` lives in `fixtures/_health.py`, not in
`services.py` — a plain helper beside `@pytest.fixture` gets misresolved as a fixture
under pytest-asyncio auto mode. `require_keycloak` means "auth works", not "the
Keycloak pod is up": in a Cognito environment it passes and the test runs against
Cognito. For a new MCP server, extend `_MCP_SERVERS` in `fixtures/services.py` —
the factory pairs the service key with its `components.yaml` name and generates
the gate. Hand-rolling one means taking `components_config`, skipping on `not
component_enabled(cfg, "<helm-name>")`, then passing the health result to
`require_reachable(...)`.

**ESRI and OGC upstream label.** The `roots-geospatial-esri-*` and `roots-geospatial-ogc-*` connectors
proxy public ArcGIS, NOAA and USGS hosts we don't own. When a test gated on
`require_roots_geospatial_esri_*` or `require_ogc_*` fails, the `conftest.py` hook
(`fixtures/_upstream_probe.py`) probes the upstream from inside the connector pod
(its own `ROOTS_ESRI_SERVICES_ENDPOINT` / `ROOTS_OGC_WFS_URL`) and adds an "ESRI
upstream" or "OGC upstream" section to the failure, plus a summary block for
failures that coincided with an outage. It is a triage label only: the outcome is
never changed, and an outage stays red. Do not turn it into a skip or a warning;
`fixtures/test_upstream_probe.py` pins that.

### Reaching roots servers
The gateway has no `/roots/<server>` routes (`roots.exposeDirectRoutes` is off),
so tests reach roots servers through Xylem's passthrough gateway MCP, as agents
do. The `roots_*_url` / `esri_*` / `ogc_*` fixtures return a
`xylem-passthrough://<server-id>` address; `create_mcp_session` opens the gateway
MCP for it and yields a `PassthroughSession` that takes and lists the server's
own tool names. The `require_<server>` gates ask Xylem's registry
(`/gateway/servers/{id}/health`). Through Xylem, dataset arguments are resolved
from the catalogue by id (pass ids, not locations) and a dataset output comes
back as a receipt — read it with `fetch_persisted_object`. Every successful call
registers its output (a `RunSQLQuery` count included) in the caller's
workspace, so pass each result to `tracked_datasets.track_output(workspace_id,
result)` for teardown deletion. No test bypasses Xylem: a roots server's own
HTTP surface (its auth, raw transport) is pinned by unit tests instead.

## Assert behavior, not shape

Banned shapes: a tautology (`assert x == y or "id" in created`); a substring check
standing in for parsing (`assert "datasets" in result_text` matches an error blob
too); "it ran" passed off as "it worked" (`assert status in ("completed",
"failed")`, `assert result is not None`); `pytest.skip(...)` on an unexpected
status code; an assertion permissive enough to accept every outcome
(`status_code in [200, 307, 400, 401, 403, 404, 405, 422]`).

Instead round-trip the data and compare it, assert the computed value, and assert
`status == "completed"` **and** that the work happened (`"tool_call" in
event_types`). A test for "X works" asserts the **result of X**, not just HTTP 200;
"reached a terminal state" is not success. Verify the thing ran **and** produced
typical output — check a plan's output dataset, assert better-than-chance accuracy
on real rows, read a tool's result. For non-deterministic or external results,
assert structure plus bounds (a geocode near the expected lat/lon) rather than an
exact match; for semantic checks on LLM text use `assert_llm(claim, ...)`.

## Clean up everything you create

Datasets, KServe endpoints, MLflow models, agents, workspaces, and grants all
outlive the test and leak into shared workspaces and RDS/S3. Delete every
resource in fixture teardown (after `yield`) or `try/finally`, so cleanup runs
even when the test body fails. For expensive shared builds (a capability build),
use a module-scoped fixture with one teardown that deletes capability → endpoint →
datasets (`build_helpers_capability.teardown_build_artifacts`) — per-test teardown
forgets the KServe endpoint. Resources an async worker reads after the test
returns go through `persistent_test_dataset`, which registers them for the
session-end sweep.

## LLM tests

Mark every Bedrock-touching test `llm` **and** gate it on `SKIP_LLM_TESTS`.
Neither switch is complete today, so use both when running without credentials
(`SKIP_LLM_TESTS=true ... -m "not llm"`): four `llm`-marked files carry no
`SKIP_LLM_TESTS` skipif (`capabilities/`: `agent/test_agent_invocation.py`,
`aspen/test_script_execution.py`, `data/test_concurrent_requests.py`, plus
`components/entmoot/test_valkey_pool_resilience.py`), and
`components/entmoot/test_context_offload.py` reaches Bedrock while being
`component`-marked, so `-m "not llm"` does not exclude it (it does honour
`SKIP_LLM_TESTS`).

## Prohibited

`unittest.mock` (`MagicMock`, `AsyncMock`, `patch`), in-memory fakes
(`InMemoryMetadataStore`, `MemoryObjectHandler`), FastAPI `TestClient` with mocked
dependencies, `pytest.skip()` for anything but a component disabled in
`components.yaml`, `pytest.mark.xfail(strict=False)`, a resource with no teardown, a test with
no suite marker.

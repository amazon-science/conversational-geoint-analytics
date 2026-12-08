---
name: roots-guide
description: Roots architecture, MCP servers, and external data integrations.
---
# Roots

Roots exposes external data sources and compute capabilities as MCP servers over
Streamable HTTP — one subpackage per server, each a self-contained adapter behind a
port, grouped into one uv package per domain
(`docs/adrs/2026/q4/roots-domain-packages.md`):

| Domain | Directory → package | Servers |
|---|---|---|
| Platform | `platform/` → `fangorn.roots.platform` | `analytics` (SQL over workspace datasets), `artifacts` |
| Generic connectors | `connectors/` → `fangorn.roots.connectors` | `openapi`, `opensearch` |
| Text processing | `text/` → `fangorn.roots.text` | `text_analysis` |
| Geospatial | `geospatial/` → `fangorn.roots.geospatial` | `spatial_analytics`, `geospatial`, `ogc`, `esri`, `stac`, `location`; `geospatial/science/` (`fangorn.roots.geospatial.science`, distribution `fangorn-roots-geospatial-science`) is the science library |
| MLOps | `mlops/` → `fangorn.roots.mlops` | `mlops`, `kserve`, `capabilities`, `predictor` |

Every package sits under the PEP 420 `fangorn` namespace
(`docs/adrs/2026/q4/fangorn-namespace-packages.md`): the code of `mlops/` is in
`mlops/fangorn/roots/mlops/`, its distribution is `fangorn-roots-mlops`, and the
namespace levels `fangorn/`, `fangorn/roots/` and `fangorn/roots/<domain>/` of a
domain distribution have no `__init__.py` (one there hides every other
distribution contributing to the namespace).

The authoritative server list is the `[project.scripts]` of each domain's
`pyproject.toml` (all but `roots-mlops-predictor`: `predictor` is not a server but a
harness running inside a KServe predictor container). Everything two or more
domains share lives in the contracts package `src/roots` (`fangorn.roots.core`; see
`src/roots/AGENTS.md`); a module only one domain uses lives in that domain —
`fangorn.roots.<domain>.common` when two of its servers share it. Domains never
import each other, `fangorn.roots.core` imports no domain, and each package declares exactly the
distributions it imports — import-linter (`src/roots/pyproject.toml`) and
`packages/tests/architecture/test_roots_declared_dependencies.py` fail the MR
otherwise. Every type deploys as a
`roots.<type>.servers[]` list in the chart values; which instances actually
*deploy* is decided by `packages/infrastructure/config/components.yaml`, keyed by
instance `name` (not type) — a server with no key never renders, which is why
`opensearch` (no entry) ships nowhere by default. `external: true` there marks a
server reaching the public internet — all of those are disabled when an environment
sets `connectors.externalDataEnabled: false`. `esri` (`roots-geospatial-esri-1`, …) and `ogc`
(`roots-geospatial-ogc-usgs`, …) are multi-instance fleets.

## Package Layout

Within `fangorn/roots/<domain>/<type>/`, `app.py` owns the `FangornMCP` instance, lifespan,
`_build_context` and `tool_scope`; `server.py` owns only `create_app()` and
`main()`. Tool modules import `app` and `tool_scope` from `app.py`, never from
`server.py`. `services/` holds pure logic with no MCP plumbing, so tests can import
it without a server. Config lives in `config.py`, except esri/ogc under `models/`.
Legacy — don't copy: `opensearch` is a single `server.py` (no `app.py`, no
`tool_scope`), and `ogc/services/tool_manager.py` does MCP registration.
Dynamic-tool servers (`esri`, `ogc`, `stac`, `capabilities`, `openapi`) build tool
schemas at runtime from discovered upstream metadata — esri/ogc via a
`ToolRegistrationManager` (`esri/services/tool_manager.py`,
`ogc/services/tool_manager.py`), stac via `StacToolRegistrationManager`
(`stac/services/tool_registration.py`), capabilities/openapi via `_dynamic.py`.
stac, capabilities and openapi also ship static `tools/` modules alongside.
Hand-written tool names are PascalCase `A-Za-z0-9`; names derived from upstream
metadata (`openapi`, `capabilities`) canonicalise to `_` — heartwood's
`TOOL_NAME_PATTERN` permits `A-Za-z0-9_.-`.

`openapi` is the generic case: one pod points at one OpenAPI 3.x spec
(`ROOTS_OPENAPI_SPEC_URL`) and builds one MCP tool per operation (path × method) at
lifespan startup, installing them into `app._tool_manager._tools` (same technique as
`capabilities/_dynamic.py`). Its `spec/` loader fetches + parses the spec and inlines
local `$ref`s (the JSON-Schema → Pydantic mapper can't follow refs); the operation
extractor fuses path/query/header params + a JSON-object body into one flat arg
schema, and the handler splits kwargs back apart by parameter `in` location before
forwarding. The spec is fetched **once at startup**, so a changed upstream spec needs
a pod restart (no live re-introspection). One caveat when editing the handler: never
put a raw OpenAPI path in a loguru message — `{name}` placeholders make loguru's
`.format(**kwargs)` raise `KeyError`; pass the path as a structured field.

## Tool Handlers

Handlers are plain `@app.tool` functions that open the per-server `tool_scope`
(`async with tool_scope(ctx) as tc:`), built once in `app.py` via
`fangorn.heartwood.mcp.create_tool_scope(_build_context)`. It handles worker-context
extraction (`workspace_id`, `tool_call_id`), `logger.contextualize`, and exception
translation: `McpError` passes through (preserving the caller's `ErrorCode`), a
`FangornError` subclass translates via its class-level `error_code`, anything else
becomes `INVOCATION_ERROR`. No custom decorators, no metaprogramming. Read-only or
passthrough servers (`analytics`, `kserve`, `openapi`) pass
`require_tool_call_meta=False`, which checks auth only instead of demanding the
gateway's `ToolCallMeta`. Errors needing a specific code call
`tc.raise_error(msg, ErrorCode.X)` in a handler, or `raise_tool_error(msg,
ErrorCode.X)` from `fangorn.heartwood.mcp` outside one — never define a local
`_raise_tool_error` (the copies in `ogc/services/tool_manager.py` and
`opensearch/server.py` are legacy — don't copy).
`spatial_analytics` uses a local `get_ctx()` in `tools/_helpers.py` instead of an
async-with scope; same extraction, inline. A data-producing body reads input
through `tc.storage` or the server's client, returns `tc.storage.empty_result(...)`
only when there are no rows and no columns (no S3 write), and ends in
`tc.storage.persist_and_respond(...)` / `persist(...)` for tables or
`persist_blob(...)` for binary content. `persist_and_respond` / `persist` store a
zero-row frame that has columns as a zero-row table, which downstream tools read as an
empty table; `empty_result` records no columns, so a tool handed its dataset is refused
with `DATASET_EMPTY`. Many branches (intersect, distance, tracks, …) still call
`empty_result` for a zero-row frame that has columns, and a connector query that
matches nothing (`fangorn/roots/core/arrow.py`) has no schema to store yet.
Paged upstreams can write page by page —
`begin_incremental()` / `append_page()` / `finalize_incremental()`, guarded by
`storage.supports_incremental`. A tool that bounds how many rows it returns
passes the bound it fetched under as `row_cap=`, and never writes its own
truncation hedge — storage declares it, in one wording, from
`src/roots/fangorn/roots/core/truncation.py`.

A tool that can **continue by cursor** uses the other contract instead, never
both: it runs through `fangorn.roots.geospatial.ogc.ingest.run_bounded_ingest` (count first,
per-dataset `IngestLimits`, cursor checks, the `Ingest status` line from
`fangorn/roots/geospatial/ogc/ingest_status.py`), takes the continuation as `ingest_cursor`
(`fangorn.heartwood.models.INGEST_CURSOR_ARG` — Xylem gates calls by that name), and
names no `row_cap`. It supplies only the connector parts: count, a stable sort
property, and the page writer, which reports the last feature id it wrote (the
next cursor's `anchor`) and whether paging stopped because the source changed
ahead of the offset. The OGC/WFS tools are the reference
(`ogc/services/tool_manager.py::_run_bounded_query`).

A tool whose result is a **reduction the agent asked for** may append a
`DATA`-labeled block after that call, so the rows reach the sandbox DataFrame in
the same call that persists them — see `src/roots/fangorn/roots/core/inline_data.py` for the
start/stop rule and the size ceiling. Producers and chainable geometry ops return
a handle only.

Per-server contexts subclass `fangorn.heartwood.mcp.BaseToolContext` — a
`pydantic.BaseModel` satisfying the `fangorn.heartwood.mcp.ToolContext` protocol, configured
`arbitrary_types_allowed=True, frozen=True`, that supplies `workspace_id`,
`tool_call_id`, `raise_error()` and `text_response()`. Client fields are
`Annotated[SomeClient, SkipValidation]`;
`SkipValidation` is required because Pydantic's isinstance check would otherwise
reject the `MagicMock()` clients unit tests pass. The context is never serialized —
it is a per-request struct of live references.

## Dataset Input Contract

Tools operating on existing datasets take `dataset: WorkspaceObject` — never a bare
ID string. The xylem gateway resolves IDs to full objects (S3 location,
`dimensions.tabular.columns`, …) before the call reaches roots, so do not call xylem
to resolve dataset metadata or S3 locations. Read through storage, not raw S3:
`read_dataset()` for spatial (GeoDataFrame), `read_arrow()` for tabular (Arrow
table); both route through the Iceberg reader for Iceberg tables, else Parquet.
A server whose tools take a `WorkspaceObject` must call
`install_location_guard(app, bucket=…, data_prefix=DataPrefixSettings().data_prefix)`
in `create_app()`, which refuses one outside the caller's workspace layouts before
the tool runs. The data prefix is `ROOTS_DATA_PREFIX` (`src/roots/fangorn/roots/core/data_prefix.py`),
which the chart renders into every roots server from `components.yaml`
`storage.prefix` — never the server's own output `ROOTS_<X>_S3_PREFIX`;
`packages/tests/architecture/test_roots_location_guard_installed.py` enforces it. The chart
renders Xylem's `XYLEM_S3_PREFIX` and capabilities' `ROOTS_CAPABILITIES_DATA_PREFIX`
from the same value, and refuses a server `env:` that sets any of the three.

A capability endpoint is the one place a `WorkspaceObject` is not read through
storage: the predictor image ships no `s3fs`, and its Pod Identity role deliberately
grants no read on the data prefix because agent-authored code runs in that pod. So
`roots-mlops-capabilities` validates the handle's location against the caller's workspace
and then presigns a GET for exactly that object (`capabilities/dataset_access.py`),
and the harness's own `read_dataset` fetches that URL credential-free. Two
consequences when touching either side: the `url` key is spelled in both
`capabilities/dataset_access.py` and `predictor/harness.py` (the image copies only
`fangorn/roots/mlops/predictor/`, so a test pins the spellings together), and a handle with no URL
is *refused* rather than read — an endpoint invoked directly, around the capabilities
server, cannot reach workspace data at all. Never persist a signed URL; mint it per
invocation.

There are two exceptions, both REST clients against the gateway so the gateway
stays the execution boundary: `fangorn.roots.platform.artifacts.xylem.XylemConnection`, used by `artifacts`
for artifact metadata/deletion and for gateway tool discovery, and capabilities'
`XylemRefreshClient` (`capabilities/clients/xylem.py`), which asks xylem to
re-introspect the server so a just-registered capability becomes discoverable. A
server needing
to reach xylem or entmoot for anything else is a sign the capability belongs in the
service that owns that state.

Storage comes from `StorageFactory.from_config(config, source_name="roots-<type>")`
in the lifespan (`IcebergStorage` or Parquet `DatasetStorage`; handlers see
`BaseStorage`). Parquet key layout is
`s3://{bucket}/{prefix}/{workspace_id}/{source_name}/{dataset_id}.parquet`, and
BLOBs use the same layout with a mime-derived extension. Xylem's `S3ObjectHandler`
reconstructs that path, so it cannot be changed unilaterally.

## Dimensions: Producers Declare

`build_dimensions()` and its `persist()` counterpart `finalize_dimensions()`, both
in `src/roots/fangorn/roots/core/storage/base.py`, are the only assembly points for output
`Dimensions` and the only places propagation runs — the written schema is only
known there.

- **Row identity is declared, never inferred.** A tool passes `identity_column=`
  because the upstream contract guarantees a unique per-row key in the frame it
  shaped. No name-based sniffing, no candidate list. Aggregations and multi-dataset
  joins declare nothing.
- **Carried axes are checked, not trusted.** `base_dimensions=` passes the input's
  dimensions raw; each axis survives via its own `propagate()` /
  `surviving_identity()` against the written columns.
- **Cardinality-changing transforms strip the tabular axis.** Fan-out joins, grouped
  dissolves and pairwise distance pass `without_tabular(dataset.dimensions)`: the
  identity column may survive in the schema while no longer being unique per row, and
  the persist boundary judges survival by column presence alone.
- A carried coordinate pair keeps the *input's* CRS. The call's `crs=` describes
  geometry it wrote, and such a call wrote none.

## Coordinate Order

Internal geometry is always `[longitude, latitude]`; PyProj transforms use
`always_xy=True`. WGS84 sources (Location, OGC after transform) hardcode
`crs="EPSG:4326"`; variable-CRS sources (ESRI) read the CRS from service metadata;
non-spatial tabular output omits `crs=`. Services that demand `[lat, lon]` axis
order are handled at the request boundary only: the WFS filter builders flip WKT
there — `fangorn/roots/geospatial/ogc/filters/cql.py` (`use_lat_lon`) and `fangorn/roots/geospatial/ogc/filters/xml.py`
(`lat_first`, exact predicates only; the default BBOX envelope states its own
order through a urn CRS). `WFSClient.uses_lat_first_filters` measures that order
per endpoint rather than reading it from a configured flag. Never
flip in `fangorn.roots.core.geometry` or in internal processing.

## Config and Runtime

Every server config subclasses `fangorn.heartwood.mcp.MCPServerSettings` with
`SettingsConfigDict(env_prefix="ROOTS_<TYPE>_", case_sensitive=False,
extra="ignore", hide_input_in_errors=True)` and declares `server_name`,
`s3_bucket`, `s3_prefix`, `warden_url`. Legacy — don't copy: esri and ogc
settings omit `extra="ignore"`, and ogc also omits `hide_input_in_errors`.
Servers running SQL construct
`fangorn.heartwood.duckdb.AsyncDuckDBPool` in the lifespan and register
`stack.push_async_callback(pool.shutdown)` — the pool owns connection lifecycle, S3
credential injection and the spatial extension; `geospatial` is the exception, using
its own memory-limited `GeospatialCompute` service and no pool.

If the server calls an upstream over mTLS (an NPE client cert), its lifespan must
call `cert = config.mtls_cert()` before the first outbound request and pass
`cert=cert` to its HTTP client. `mtls_cert()` validates the mounted cert/key and
CA bundle (fail-loud, pod not-Ready on a broken mount) and returns the httpx
`(cert, key)` pair or `None`; `client_cert_path` / `client_key_path` /
`ca_bundle_path` (the last aliased from `SSL_CERT_FILE` / `CA_BUNDLE_PATH`) are
inherited from `MCPServerSettings`, so a connector adds no config for them.

`main()` must start the server with
`fangorn.heartwood.mcp.run_server("fangorn.roots.<domain>.<type>.server:create_app", config, factory=True)`,
never `uvicorn.run` directly (enforced by
`packages/tests/architecture/test_roots_server_entrypoints.py`). `run_server` forwards
`timeout_keep_alive` and `timeout_graceful_shutdown`; the keep-alive default (125s)
deliberately exceeds Envoy's upstream idle timeout (120s); if uvicorn reaps an idle
connection first, Envoy dispatches onto it and the client sees an intermittent
`503 UC`. The chart starts every Roots server through its `roots-*` console script,
so `main()` sets the keep-alive. A container whose command is `uvicorn` skips
`main()`; for those the chart appends `--timeout-keep-alive` from
`global.serverKeepAliveSeconds`.

## Architecture Invariants

Enforced by `packages/tests/architecture/test_roots_*.py`:

- Roots imports only public `fangorn.roots.geospatial.science` paths — never an underscore-prefixed
  module. If a needed symbol has no public path, export it from `fangorn.roots.geospatial.science`.
- The entity-role parameter is spelled `entity_id_col` across every
  `spatial_analytics` tool and the matching entmoot sandbox SDK. `entity_col`,
  `mmsi_col`, `id_col` and friends must not reappear.

## Tests

Unit tests live in `packages/roots/<domain>/tests/<type>/` (the contracts' own in
`src/roots/tests/`); integration tests live in
`packages/tests/integration/components/roots/<type>/` and never beside a package. Handler
tests invoke `@app.tool` functions in-process against a mocked context and must
pass every parameter explicitly — calling the decorated function directly does not
resolve its `Field` defaults. Servers requiring env config set it via
`os.environ.setdefault` before importing the tool module.

Unit tests never need a database: Postgres stores are tested over fakes of the asyncpg
pool/connection (SQL text, bound parameters, transaction use, row mapping); behaviour
that is the database's own belongs in `packages/tests/integration/`, and an uncovered
one is named as a known gap in the unit test module's docstring.

## Adding a Server

All of these must be touched. In the domain's `packages/roots/<domain>/`:
`fangorn/roots/<domain>/<type>/` (package; its `create_app()` calls
`install_location_guard` if a tool takes a `WorkspaceObject` — see "Dataset Input
Contract"), `pyproject.toml` (`roots-<type> = "fangorn.roots.<domain>.<type>.server:main"`
under `[project.scripts]`, and every distribution the server imports under
`dependencies`), `tests/<type>/`. A server that fits no domain is a new domain: its
own `packages/roots/<domain>/` with a `pyproject.toml` (distribution
`fangorn-roots-<domain>`, code under `fangorn/roots/<domain>/`), a workspace member in the
root `pyproject.toml`, a `--package fangorn-roots-<domain>` in the python Dockerfile, and an entry in the
import-linter independence contract. In `packages/infrastructure/`:
`config/components.yaml` (one key per instance `name`, plus `external: true` if it
reaches the internet); under `helm/fangorn/templates/` — `_helpers.tpl` (type
defaults block: `command`/`port`/`s3EnvVar`; an unknown type falls through to an
empty `s3EnvVar` and renders an invalid empty env-var name), `mcp-servers.yaml`
(iteration block → Deployment+Service) **and** `configmaps.yaml`
`fangorn.serverRegistryServers` (iteration block → `servers.json` →
registration); an MLOps-gated type wraps both blocks in `fangorn.mlopsEnabled`.
**These last two are separate per-type blocks that must stay in sync**: a type in
`mcp-servers.yaml` but not `serverRegistryServers` deploys but never registers
(the `opensearch` bug).
`packages/infrastructure/helm/tests/test_connector_registration.py` guards it —
add the type to its `_TYPES` list (values key, MLOps-gated, expected
`tool_group`). Making this iteration dynamic so a new type needs zero chart edits
is tracked as a follow-up. Values keys are camelCase (`spatialAnalytics`,
`textAnalysis`). Also `helm/fangorn/values.yaml` (server definition with
env/resources; a per-environment connector — esri, ogc, stac, opensearch,
openapi — keeps `servers: []` there with only `defaults`, and its instances live in
each `clusters/<env>/values.yaml`);
`helm/gateway/templates/httproutes.yaml` and `backendtrafficpolicy.yaml` (add to
`$serverTypes`, or to the `gateway.mlopsEnabled` `append` block if MLOps-gated);
`helm/gateway/values.yaml` (routing entry); `clusters/local/values.yaml` (hot
reload — `--reload-dir` on `/app/src/roots` and `/app/packages/roots/<domain>` — and
AWS credentials). In `packages/tests/integration/`:
`fixtures/services.py` (`ServiceConfig`, URL fixture, require fixture),
`conftest.py` (import the new fixtures), `components/roots/<type>/` (integration
tests).

A registered server carries a `tool_group` discriminator, set in its
`configmaps.yaml` registry entry, that scopes how the SDK surfaces its tools:
`data-layers` for data connectors (esri, ogc, stac, opensearch,
openapi), `capabilities` for the SEADS capabilities server, unset otherwise —
including the external `location` and `textAnalysis` services. A data connector
registered without `data-layers` deploys but never appears in `data.sources`.
Registration is `make register-servers` (laptop) or `make register-servers-job`
(in-cluster; required when auth is an externally managed Keycloak).

Wire tracing or the connector serves tools but is invisible in Tempo:
`create_app()` calls `configure_tracing()` + `instrument_http_clients()`, and the
lifespan registers `stack.callback(shutdown_tracing)` first (LIFO, so it runs
last) — mirror any shipped `server.py`/`app.py`.

Adding an entry point requires a Docker image rebuild
(`make build-python-dev IMPORT_TO_K3S=true`): hot reload mounts source but does not
create new console scripts in `.venv/bin/`. For Helm chart patterns, see
`packages/infrastructure/AGENTS.md`.

To add a connector to an **air-gapped** deployment: the bundled OpenAPI and
OpenSearch connectors need no image build — add the server to the chart's server
list (plus its `components.yaml` key) and register it in-cluster
(`make register-servers-job`). A *custom* connector package needs an image
rebuild: build the images from source with the connector on your own branch
(the custom-connector note in `docs/deployment/air-gapped.md`).

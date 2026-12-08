# Roots servers as domain packages

> **Status:** Accepted
> **Component:** Roots
> **Author:** Platform Team
> **Created:** 2026-11-29

## Context

Every Roots server lives in one distribution, `src/roots` (`import roots`): sixteen
servers, the shared `common/` modules and one dependency list that is the union of
everything any server needs. Nothing stops one server importing another's
internals, and several do (`analytics` → `mlops`, `openapi` → `capabilities`). A
server cannot be built, tested or reasoned about apart from the rest, and the
dependency list cannot say which server needs what (`kserve`, `mlflow`, `xgboost`
and `gtfs-realtime-bindings` are installed for an OGC connector).

The fork no longer takes upstream's Roots changes by cherry-pick (the final
upstream sync has landed), so the path churn this restructure causes is no longer
a cost.

## Decision

Split Roots into **one contracts package** and **one package per domain**.

### `src/roots`: contracts and base classes

`src/roots` (`import roots`) keeps only what two or more domains share: the
storage layer (`roots.storage`) and the modules it is built on (`roots.arrow`,
`roots.paging`, `roots.truncation`, `roots.geometry`), the dataset and workspace
location helpers (`roots.data_prefix`, `roots.workspace_location`,
`roots.inline_data`), the S3 URI helpers (`roots.s3`), and the JSON Schema →
Pydantic field mapper the dynamic-tool servers share (`roots.schema_fields`). The `common/` level is removed: in a
package that holds nothing else it carries no meaning. `src/roots` holds no
server, no `[project.scripts]` entry and no domain logic, and it imports no
domain package.

A module moves into `src/roots` only when a second domain needs it; a module only
one domain uses lives in that domain.

### `packages/roots/<domain>/`: implementations

Each domain is its own uv workspace member and distribution, imported as
`roots_<domain>.<server>`:

| Domain | Directory | Import | Servers |
|---|---|---|---|
| Platform | `packages/roots/platform/` | `roots_platform` | `analytics` (pure SQL over workspace datasets), `artifacts` |
| Generic connectors | `packages/roots/connectors/` | `roots_connectors` | `openapi`, `opensearch` |
| Text processing | `packages/roots/text/` | `roots_text` | `text_analysis` |
| Geospatial | `packages/roots/geospatial/` | `roots_geospatial` | `spatial_analytics`, `geospatial`, `ogc`, `esri`, `stac`, `location` |
| MLOps | `packages/roots/mlops/` | `roots_mlops` | `mlops`, `kserve`, `capabilities`, `predictor` (the KServe harness) |

Each domain directory holds `pyproject.toml`, the `roots_<domain>/` package,
`tests/<server>/` and its `[project.scripts]` (the `roots-<server>` entry points
keep their names, so charts and registrations are unchanged).

`fangorn_science` moves into the Geospatial domain as its own distribution,
`packages/roots/geospatial/fangorn_science/`. Its import and distribution names do
not change: the agent sandbox allowlists `fangorn_science` by name, the predictor
image and training Jobs install it, and models already registered in MLflow
pickle its classes.

Two server-level changes come with the split:

- **`nyctransit` is deleted**, not moved.
- **`ScoreDataset` moves from `analytics` to `mlops`.** Scoring a dataset with a
  registered model is MLOps; with it gone `analytics` is a pure SQL server and
  imports nothing from MLOps. The model loader, the MLflow signature reader and
  the capability transport helpers move with it into `roots_mlops`.

### Isolation is enforced, not documented

- **Import contracts** (import-linter, one config covering every Roots package):
  the domains are mutually independent; `roots` imports no domain;
  `fangorn_science` imports no Roots package; no Roots package imports `entmoot`
  or `xylem`; and no platform service (`heartwood`, `warden`, `xylem`,
  `entmoot`) imports a Roots package.
- **Declared dependencies.** Each package declares exactly the distributions it
  imports. An architecture test parses every module of every Roots package and
  fails on an import whose distribution the package does not declare, and on a
  declared dependency nothing imports (runtime-only drivers and plugins are a
  named, commented allowlist). The union dependency list is gone: a domain gets
  `kserve` only if it imports `kserve`.
- **No shims.** No module re-exports an old path. Every import, entry point,
  uvicorn factory path, reload directory, Dockerfile path and doc reference moves
  in the same change, and a test fails if any tracked file names a pre-split
  server path (`roots.<server>`, `roots.common`, `src/roots/roots/<server>`),
  except dated records (ADRs, investigations).

### Build and deploy

One Python image still carries every domain: the Dockerfile copies
`packages/roots/` and syncs each domain package. Local hot reload watches
`/app/src/roots` and the server's own domain directory. Per-domain images are a
later, separate decision.

## Consequences

- A domain can be read, tested and versioned alone; its dependency list says
  what it needs.
- A new server goes in an existing domain, or a new domain with its own
  `pyproject.toml`; the contracts package changes only when a second domain
  needs something.
- Cross-domain reuse is a deliberate move into `src/roots`, reviewed as such,
  never an import across domains.
- Upstream Roots commits no longer apply by path; bringing one over is a manual
  port.
- Unit tests for Roots servers live under `packages/roots/<domain>/tests/`, not
  `src/`. The repository's test-placement rule is updated to say so.

## Alternatives considered

- **A PEP 420 namespace (`roots.<domain>.<server>`)** reads as one tree, but
  `roots` would stop meaning "contracts", import-linter and setuptools both need
  special handling for namespace packages, and `roots.geospatial` is already a
  server name.
- **One distribution per server.** Sixteen `pyproject.toml` files for servers
  that share most of their dependencies within a domain; the domain is the unit
  that is built and owned together.
- **Leaving servers in `src/roots` with import-linter layers only.** Enforces
  imports but not dependencies, and keeps one union dependency list.

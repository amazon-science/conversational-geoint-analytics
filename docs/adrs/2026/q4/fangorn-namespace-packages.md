# One `fangorn.*` import namespace

> **Status:** Draft
> **Component:** All Python packages
> **Author:** Platform Team
> **Created:** 2026-11-29
> **Supersedes:** in [Roots servers as domain packages](roots-domain-packages.md),
> the `roots_<domain>` import names, the decision to keep `fangorn_science`'s
> name, and the rejected "PEP 420 namespace" alternative

## Context

Every first-party distribution is a top-level import of its own: `heartwood`,
`warden`, `xylem`, `entmoot`, `roots`, `roots_platform`, `roots_connectors`,
`roots_text`, `roots_geospatial`, `roots_mlops` and `fangorn_science`. Nothing in
a name says which are Fangorn's, which are Roots domains, or what a domain
contains, and the names that reach runtime do not lead back to code. A trace or
eval naming `roots-spatial-analytics_AnalyzeSignal` reaches its server only
through the `[project.scripts]` tables (`roots_geospatial.spatial_analytics`).

Roots is heading towards worker fleets behind MCP servers, so one capability
will be several processes (a server and its workers). The MLOps capability
builder trains and serves domain code: today it declares `fangorn-science` as a
dependency only so the library lands in the training and predictor image
(`packages/roots/mlops/pyproject.toml`), and names it in its deploy checks
(`roots_mlops/mlops/validation.py`). A second domain library is expected (text
processing), so that coupling by name will not scale.

`fangorn_science` is also allowlisted in the agent sandbox
(`SandboxConfig.for_data_science`) and pre-imported by the worker. The sandbox
does not need it: domain techniques run inside MLOps training Jobs and
predictors, and inside the domain's own servers.

## Decision

### The namespace

Every first-party Python package lives under one PEP 420 namespace, `fangorn`.
Namespace levels (`fangorn/`, `fangorn/roots/`, `fangorn/roots/<domain>/`) have
**no `__init__.py`**, so several distributions can contribute to each.

| Distribution | Import | Today |
|---|---|---|
| `fangorn-heartwood` | `fangorn.heartwood` | `heartwood` |
| `fangorn-warden` | `fangorn.warden` | `warden` |
| `fangorn-xylem` | `fangorn.xylem` | `xylem` |
| `fangorn-entmoot` | `fangorn.entmoot` | `entmoot` |
| `fangorn-roots-core` | `fangorn.roots.core` | `roots` |
| `fangorn-roots-<domain>` | `fangorn.roots.<domain>.<capability>` | `roots_<domain>.<server>` |
| `fangorn-roots-geospatial-science` | `fangorn.roots.geospatial.science` | `fangorn_science` |

The contracts package is `fangorn.roots.core`, not `fangorn.roots`. A regular
`fangorn.roots` package would stop domain distributions from contributing to the
namespace, and a namespace that cannot hold modules keeps the contracts in one
named place. This answers the earlier objection that `roots` would stop meaning
"contracts". The `roots.geospatial` name clash goes away by renaming the
`geospatial` server, which would otherwise read as
`fangorn.roots.geospatial.geospatial`.

Distribution, directory and namespace match one-to-one: each distribution has
its own directory, which keeps today's flat layout with the namespace inside it
(`src/xylem/fangorn/xylem/`,
`packages/roots/geospatial/science/fangorn/roots/geospatial/science/`), and a
test asserts the mapping. Directories do not move, so hot-reload mounts and
`--reload-dir` paths are unchanged.

### Capabilities, not processes

The unit below a domain is a **capability** module that holds its `server` and
(later) `worker` modules. Runtime identifiers derive from the capability path,
not from the process: `fangorn.roots.<domain>.<capability>` serves as
`roots-<domain>-<capability>` (underscores become hyphens, since
`SERVER_ID_PATTERN` allows no dots), and a connector that runs one server per
external endpoint (OGC, ESRI, STAC, OpenAPI, OpenSearch) appends `-<instance>`
(`roots-geospatial-ogc-noaa`). The id is the console script's name, the server's
default `server_name`, every Helm server entry's `name`, the prefix of its
qualified tool names, and the name of its Deployment, Service and HTTPRoute
(`fangorn-<id>`). The URL path `/roots/<routePath>` is unchanged.
`packages/tests/architecture/test_roots_server_ids.py` checks the derivation,
so moving a module fails CI and forces a deliberate rename of a public id. It
never changes an id silently.

Three capabilities are renamed so their id does not repeat its domain:
`mlops.mlops` (train, deploy, the model registry, runs, scoring) is
`mlops.training`; `text.text_analysis` (Textract document analysis) is
`text.documents`, matching the `documents` SDK namespace; `geospatial.geospatial`
(buffer, intersect, union, distance) is `geospatial.geoprocessing`.

Qualified tool names keep their 64-character limit (`MAX_TOOL_NAME_LENGTH`), so
longer ids leave less of it to the tool: a capability name may be 39 characters
(`roots-mlops-capabilities_`, was 45), and an OGC layer tool generated for
`roots-geospatial-ogc-noaa` 38 (was 48) before it is truncated. Dropping the
`roots-` prefix would return six characters; it is kept because the id says who
owns the server.

### Domain science libraries

A domain may have one **science** library, `fangorn.roots.<domain>.science`: its
pure techniques (numpy, pandas, scipy, scikit-learn and similar; no MCP, HTTP,
database or cloud clients), which capability code imports for training and
serving. Adapters to external services (Textract, Translate, OGC, …) are never
science; they are capabilities.

- **Separate distribution.** The builder's runtime image installs a domain's
  science library without its servers.
- **Pure, enforced.** Import-linter: a science library imports nothing from
  `fangorn.roots` except `fangorn.roots.core`, including its own domain's
  capabilities.
- **The builder does not name domains.** The images are the list: the
  predictor Dockerfile installs each science library, and the python image
  syncs each one for training Jobs. A test checks both against the workspace's
  science libraries. roots-mlops has no dependency on any of them, and its
  deploy check allows compute code to import a first-party package only if it
  is a science library, recognised by its place in the namespace
  (`fangorn.roots.<domain>.science`), since the predictor image holds nothing
  else of ours. Adding a domain library is one distribution plus one install
  line per image. Plugin discovery (entry points) is deferred until domains are
  added outside the core team.
- **Not in the agent sandbox.** `fangorn_science` leaves the sandbox allowlist,
  the worker preload and the chat prompts, so agents reach domain techniques
  only through the gateway (capabilities) or through a build. The
  `model-building` skill keeps its guidance for `training_code` and
  `predictor_code` but no longer claims the notebook has the library. It lists
  the catalogue as text, with a doc-accuracy test, instead of calling
  `catalog()`.

### Guards

- A test fails on an `__init__.py` at any namespace level. One stray file hides
  every other distribution with no error.
- Import-linter contracts are restated as prefix rules (`fangorn.roots.*`
  imports no `fangorn.entmoot` or `fangorn.xylem`; domains are mutually
  independent; science is pure).
- The existing no-shims rule holds: no module re-exports an old path, and a test
  rejects pre-rename import paths outside dated records.

## Migration

Delivered as separate changes, in this order:

1. **Sandbox removal.** Run the `automl` and `golden` evals before and after,
   and update their ground truth.
2. **The rename**, in one scripted pass (imports, `mock.patch` targets,
   distribution names, uvicorn factory and `--reload-dir` paths, Dockerfiles,
   import-linter, ruff `known-first-party`). Commit the codemod with it so an
   open branch can rerun it rather than resolve conflicts by hand. No
   half-migrated state, with `roots_*` beside `fangorn.*`, is merged.
3. **Decouple MLOps** from the science library by name (the runtime image list,
   and `validation.py`).
4. **Derive server ids** from the capability path, renaming them everywhere they
   are declared (registrations, Helm values, eval `expected_tools`, the sandbox
   SDK `_SERVER` constants), with `scripts/codemods/roots_server_ids.py`.

**No backwards compatibility.** Nothing deployed or stored is migrated or
aliased:

- Saved scripts and capability code that import `fangorn_science` (including
  digest-verified `predictor_code` that capability rollback redeploys) stop
  working. Capabilities are rebuilt when needed, not rolled back across the
  rename.
- Models that cloudpickled a reference to a `fangorn_science` function no longer
  load.
- Stored rows keyed by an old server id no longer match anything. Migrations
  delete the old ids' `xylem.mcp_servers` rows (cascading to their tools and the
  overrides they carry) and drop rate limits keyed by them, as a revision of the
  tool settings recorded in their history. Tool invocation history keeps the old
  ids.

## Consequences

- An import path states the component, domain and role; a runtime id leads to
  a file without a lookup table.
- Adding a domain library is one new distribution and one line in the runtime
  image list.
- Namespace packages need tool configuration (ruff first-party, type checker
  namespace handling, pytest import mode), and one failure mode, a stray
  `__init__.py`, is silent without the guard test.
- The rename touches about 2,000 files and conflicts with every open branch.
- Capabilities, saved scripts and tool settings created before the rename do not
  carry over.

## Deferred

- **Cross-domain primitives.** Parts of `fangorn_science` are not geospatial
  (`stats.py`, most of `scoring/entity.py`). When the text science library
  arrives, the generic parts move to `fangorn.roots.core` (or a shared science
  package) rather than text importing the geospatial library.
- **Sandbox SDK names** (`spatial.*`, …) deriving from the domain path. This
  changes what agents write and needs its own eval run.
- **Entmoot–Xylem convergence.** If the two merge, pick the merged package's
  name before step 2 to avoid renaming twice.

## Alternatives considered

- **Keep flat `roots_<domain>` names.** No migration cost, but names stay
  unrelated to each other and to runtime ids, and a second domain library has
  no obvious home.
- **`fangorn.geospatial.science` (a top-level domain namespace).** Its only
  reason was the sandbox import; once the sandbox no longer needs the library it
  belongs with its domain.
- **Entry-point discovery of science libraries now.** Indirection with one
  library to discover: nothing would name `science` where it is used.

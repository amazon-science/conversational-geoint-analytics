---
name: xylem-guide
description: Xylem data transport layer — MCP gateway, dataset catalogue, server registry, and workspace object storage.
---
# Xylem

Data transport layer and central hub: roots servers register with it, entmoot calls tools
through it, workspace objects are catalogued by it. The DuckDB pool and CTE query service are
heartwood components (`fangorn.heartwood.duckdb`) whose lifecycle xylem owns — query execution itself is
not xylem code. Entmoot is a separate microservice: no cross-imports, HTTP only. DDD layering is
enforced by import-linter contracts (hook `xylem-import-linter`), so a misplaced module fails CI.

`GatewayService` (`domain/services/gateway.py`) is a **deprecated facade** — still what
`XylemResources` constructs and what handlers receive, so it cannot be deleted piecemeal; new code
composes `ObjectCatalogueService` / `RegistryService` / `DiscoveryService` / `InvocationService`
directly. `InvocationService` delegates to `DatasetReferenceResolver` (arguments → refs) and
`ToolResultPersister` (result → catalogue) over typed DTOs.

`XylemResources._initialize_resources()` wires in dependency order; out-of-order insertion fails
startup. `XYLEM_POSTGRES_DSN` is **required** — `_initialize_resources()` raises without it, and
a registry initialization failure re-raises as a `RuntimeError` (naming `XYLEM_POSTGRES_DSN` when
it is a connection `OSError`). Passthrough `refresh_tools()` / `start_periodic_refresh()` must run
**after** the registry is populated; the lineage service is built later, in the REST lifespan, via
`set_lineage_service()`.

## Interfaces: REST + three MCP surfaces

| Mount | Surface |
|-------|---------|
| `/api/v1/...` | REST: datasets, objects, upload, lineage, contracts, gateway |
| `/api/v1/datasets/mcp` | Workspace MCP — built-in tools only, deliberately **no** passthrough |
| `/api/v1/gateway/mcp` | Gateway MCP — passthrough tools proxied from registered servers |
| `/mcp` | Combined (built-in + passthrough), kept for existing clients |

All three mount with `fail_on_auth_error=True`.

- Envoy strips the `/xylem` prefix before a request arrives, so it must never appear in a route
  path — only in rendered docs/spec URLs (`register_gateway_docs`).
- FastAPI's `root_path` is deliberately unused: starlette `Mount`s fold `root_path` into child
  scopes and would 404 the MCP apps.
- `AUTH_EXCLUDE_PATHS` (`api/rest/main.py`) is pinned by `tests/api/test_auth_perimeter.py`;
  adding an exclusion means editing that expected set too, so it cannot happen silently.
- `XYLEM_TIMEOUT_KEEP_ALIVE` is read only by `xylem-server` (`main()`); the deployed value comes
  from the chart (see `packages/infrastructure/AGENTS.md`).
- Every built-in tool on the workspace MCP app declares `readOnlyHint`. `register-servers.sh`
  introspects that app, and the registry stores an undeclared hint as `read_only_hint = False`.
  The tool then loses its `read-only` capability tag, so the console shows it as one that may
  write and a `read_only=true` tool search leaves it out. Lineage is not affected: calls on
  this server are never recorded. `tests/mcp/test_tool_annotations.py` pins the read-only set.
- A registered server's tools are only what its endpoint answers; no request supplies them, and
  every refresh re-reads the endpoint. The request rules are in
  `docs/deployment/external-mcp-servers.md` ("Registering a server").
- `MCPConnector` uses the transport each registration declares — no fallback between them:
  `STREAMABLE_HTTP` (primary) and `SSE` both send headers carrying auth and workspace context
  from `RequestContext`; `STDIO` gets no trace propagation.

## Tool Result Persistence — declared, not sniffed

`ToolResultPersister.persist()` routes content by **annotation label**, in order; there is no
size or shape heuristic:

| Label | Handling |
|-------|----------|
| `DATASET` | Bytes already in S3; register metadata via `catalogue.register_output()`. Artifact = `output.ref.model_dump()` (a `WorkspaceRef`). |
| mime-typed, no dataset label | DOCUMENT blob; artifact is flat `{id, title, source, mime_type, size}`. |
| `PREVIEW` | Bounded assistant-facing sample kept beside the receipt. Capped by `XYLEM_MAX_PREVIEW_CHARS` (4000) — oversized is dropped, not truncated. |
| anything else | Nothing persisted. |

`DATA` is **not** in that table: it is not persistence. Full rows are machine-facing,
read off the worker's content in `_finalize_invocation` — the same pass that keeps the
block out of `content` — and carried on `ToolInvocationResult.data`, which
`to_serializable()` merges onto whatever the SDK reads. They are deliberately not
handled by the persister and not a key inside `artifact`: rows are the tool's output,
the artifact is the catalogue's record of it, and a failed catalogue write must not
invalidate the rows or leak them. See `test_invocation_persistence_fold.py`.

When something persists, `result_summary` (a `DatasetReceipt` projection of the validated
`WorkspaceObject`) replaces the payload the LLM sees, and since previews are selected by label an
unlabeled raw dump is stripped regardless of size. When nothing persists, the content passes
through unchanged apart from any `DATA` block. Persistence is best-effort for documents and
unparseable content: a failure logs and passes the content through. A `DATASET` output the catalogue
cannot register is not: its id would resolve to nothing, so the call becomes an error
(`SERVICE_UNAVAILABLE`, or `INVOCATION_ERROR` for a malformed payload) with `persisted=False` and no
id in the result. The other exception is a `DATASET` output whose id is already catalogued in the
workspace: `register_output` is an upsert, so replacing that row asks Warden for the
`write_output` action (`WRITE_OUTPUT_ACTION`): the dataset's `write` grant with only the `execute`
scope, so a scheduled run can still revise its own output (`dataset_grant_check`, wired from
`check_dataset_grant`; unwired refuses). Any new output path sends `write_output`, not `write`,
which `/authorize` refuses a run token (see "A token's scopes cap what it is granted" in
`src/warden/AGENTS.md`). A refusal turns the
call into a `PERMISSION_DENIED` error rather than a silent unpersisted success. Because roots servers
key their bytes on the caller-supplied `tool_call_id`, the same check runs before dispatch: a taken
id the caller can't write is refused with `PERMISSION_DENIED`, never reaches the worker, and is not
recorded in lineage (only a warning log). A call carrying an `ingest_cursor` argument (a connector
continuation, `fangorn.heartwood.models.IngestCursor`) is checked the same way before dispatch, because the
connector appends to the cursor's dataset: the cursor must decode (`VALIDATION_ERROR`), belong to
the caller's workspace (`PERMISSION_DENIED`), name a catalogued dataset (`DATASET_NOT_FOUND`), and
pass the dataset's `write_output` check (`PERMISSION_DENIED`); an unwired catalogue or grant check
refuses.

Roots progress sets `DatasetStatus.COLLECTING` (progress 0) or `PROCESSING`, never `COMPLETE` —
that is set only once the `WorkspaceObject` is received and registered, otherwise progress=100%
can land before the S3 write finishes. `/invoke` runs under `_run_with_disconnect_guard`: a
client disconnect cancels the call after a 5s grace period. `/invoke/stream` has no grace — it
checks for a disconnect between events and stops streaming.

## Dataset Argument Resolution

`DatasetReferenceResolver.resolve_arguments()` expands bare dataset IDs before a call reaches a
roots server. Contract: **roots tools never call back to xylem** for metadata.

| Argument shape | Resolution |
|----------------|------------|
| `dataset`, `dataset_*`, `*_dataset`, `document`, `document_*` (excluding `dataset_id`, `document_id`, and `*_location`) | Bare ID, `{"id": ...}` or `{"dataset_id": ...}` → full ref dict (`as_tool_input()`) |
| `datasets` | List of IDs/refs; each element classified individually |
| `*_location` (legacy) holding a non-`s3://` value | Resolved to a bare S3 URI |
| `*_location` holding a raw `s3://` URI | Forwarded unchanged only if inside the caller's own workspace layouts in the expected bucket (`check_workspace_location`); otherwise `DataUnavailableError` |

- Resolution is the **authorization boundary**. Both paths share `_dataset_id_of`, and every
  ref is re-resolved through the catalogue for the caller's own workspace only: another
  workspace's dataset id is not found there, so it fails like any wrong id (data crosses
  workspaces only by copy; REST reads by id, listing, search and lineage are scoped the
  same way — there is no fallback to another workspace). A caller-supplied `location` / `table_name` is ignored, never forwarded to a worker. A ref that
  names storage but carries no id raises `DataUnavailableError` — there is nothing to authorize.
- Failure is **loud**: an unresolvable single-param ID raises `DataUnavailableError` naming id,
  param, and workspace, distinguishing "not found" from "exists but has no storage location";
  another case is a stored location outside its workspace. A `status=empty` dataset with no
  location raises `DatasetEmptyError` (`DATASET_EMPTY`): it matched no rows and recorded no
  columns, a normal outcome rather than a failed write. In the `datasets` path a not-found
  id refuses the whole call (`DatasetReferenceNotFoundError`, naming every missing id), so a
  tool never runs on a silent subset of its inputs; an element that is found but unreadable
  (including an empty one with no location) is skipped, and the call fails only if nothing
  resolved. A bare id left in the arguments resurfaces one hop away as an opaque
  `FileNotFoundError` from `read_parquet`.
- **No workspace, no data.** A call with no workspace that names data at all (a `datasets` list,
  a non-null dataset-shaped param, or a non-empty `*_location`) raises `DataUnavailableError`:
  there is nothing to authorize it against. A call that names none (a geocode) passes untouched.
- Input is not mutated: `resolve_arguments` shallow-copies, so nested refs must be copied first.
- **A `WorkspaceObject` parameter must be named to match one of those shapes.** The name is the
  only thing the resolver keys on, and an unmatched one fails twice over with neither error
  naming the cause: the gateway flattens the param's `$ref` schema to `string` (`extract_json_type`
  falls through), so a dict is rejected at the gateway, while a bare id passes through unresolved
  and fails the worker's own `WorkspaceObject` validation one hop later. `document` is in the list
  because roots-text-documents takes a PDF BLOB; add a shape here rather than misnaming a param.

## Workspace Isolation is Manual

Primary key is `(workspace_id, dataset_id)`. Every query filters by `workspace_id` but nothing
enforces it — a method omitting the filter breaks isolation silently. There are no
cross-workspace reads: every catalogue lookup takes the request's one `workspace_id`, and
lineage elides dataset nodes with no record there. Dataset-level access is a fail-closed
Warden grant check (no grant, no access). Stored and registered locations are checked:
`validate_workspace_location` (`domain/services/location_validation.py`) rejects an S3 location
that is not strictly inside one of the workspace's three key layouts — `xylem/<ws>/`,
`xylem/iceberg/<ws_ns>/`, `<ws>/` at the bucket root, defined once in
`fangorn.heartwood.utils.workspace_layout` — or that has a `..`, `//` or a glob before the workspace
segment. It runs at registration (`/datasets/register` and `/object/register`, 403) and again on
every read of a stored location: DuckDB reads go through `workspace_read_expr` (the only
`build_read_expr` caller), and the resolver, download minting and the S3 handler call
`validate_stored_location` / `check_workspace_location`.

**Raw SQL is not covered yet.** These checks apply to dataset ids and `WorkspaceObject`
locations, not to SQL text. A `RunSQLQuery` body that names a path itself
(`read_parquet('s3://…/xylem/<other-ws>/…')`, or a glob) reaches DuckDB unchecked, and DuckDB
reads S3 as the platform role, which can read every workspace. That stays open until #1044
Phase 2 runs DuckDB in a worker with no platform credentials. Phase 1's scoped reader role does
not close it alone: while DuckDB shares a pod with the platform role, a query can pick that role
back up with `CREATE SECRET`.

## Server Registry and Tool Search

Registry changes flush the discovery enumerate cache via a tools-changed listener.
`search_tools()` blends lexical `tsvector` rank with cosine similarity over Bedrock embeddings;
`enumerate_tools()` is the unranked paginate-then-filter path. Embedding happens at registration,
**outside** the DB transaction and best-effort: a Bedrock failure stores the tool without an
embedding and degrades it to lexical-only, never a registration failure. A vector whose width
differs from `XYLEM_TOOL_SEARCH_EMBEDDINGS_DIMS` is rejected at embed time rather than stored — a
mismatched vector scores cosine 0.0 for every query, i.e. "semantic search silently stopped
working". Curating an override re-embeds one tool.

## Pagination

Both codecs in `utils/pagination.py` are opaque base64. **Use keyset for any list a client
scrolls while it is being written to**, including anything ordered `created_at DESC`: an offset
names a *position*, so concurrent inserts shift later pages and the reader silently skips rows.
In `PostgresMetadataStore.list_datasets_keyset` the sort key is `(created_at, dataset_id)` — the
table **column**, not `metadata->>'created_at'` — and the `dataset_id` tiebreak is load-bearing
because `created_at` defaults to `NOW()`, so a burst of writes shares a timestamp and paging
repeats or skips rows with no concurrent writes at all. Filter a single workspace with
`workspace_id = $1`, never `= ANY($1::text[])` (bitmap scan, sorts every row before `LIMIT`). A
malformed keyset cursor returns 400 — never fall back to page one, it duplicates rows the client
holds.

## Catalogue Model and Responses

`WorkspaceRef` — the consumer projection carried by every `DATASET` artifact — is anchored in the
OpenAPI spec by `GET /api/v1/contracts/workspace-ref` so `make codegen-types` emits it; the
`openapi-codegen-check` hook fails a commit that changes the model without regenerating. Its
capabilities are **derived** from source fields, never shipped as denormalized booleans.

## Object Storage

S3 keys are workspace-scoped. Deletes prefer the stored `location` (`_key_from_location`) over
reconstructing the key: reconstruction is an independent second derivation, and when it disagrees
S3's idempotent delete still reports success — dropping the metadata row while orphaning the real
object with nothing pointing at it. Reconstruct only when `location` is absent, non-`s3://`, or
outside this handler's bucket/prefix or the object's own workspace.

`s3_handler.py` imports `fangorn.xylem.domain.objects` **inside** methods (`# noqa: PLC0415`): the domain
depends on the handler through its port, so a module-level import would be circular. Browser
uploads go `POST /upload/presign` → `/upload/complete`. `DatastoreClient` (`fangorn.xylem.client`) has no
callers — don't build new write paths on it.

Upload is a **catalogue producer**, not a parallel write path: `UploadService`
(`domain/services/upload.py`) only signs the URL and HEADs to confirm the bytes landed. The object
itself is opened, closed, expired and projected by `ObjectCatalogueService`, so an uploaded object is
catalogued exactly like any roots server's output. `UploadService` never touches
`WorkspaceMetadataStore`.

`create_pending` is the lifecycle's **open** half (paired with `complete` / `fail`) and takes a
declared `WorkspaceObject` — the same type `register_output` takes once a producer's bytes exist.
**It takes the declared shape; it never imposes one** (structure, mime type, table format). It
resolves and stores `location` when the declaration leaves it empty, so the key is derived once by
the layer that owns storage.

**There is exactly one ref projection.** `catalogue.ref_for()` delegates to
`WorkspaceRef.from_metadata`, and deliberately passes `title` rather than `DatasetMetadata.table_name`
— that computed field is a *different* derivation (PascalCase `VesselPings` vs the canonical
snake_case `vessel_pings`), so forwarding it would hand clients a different table name for the same
object than the MCP and gateway paths do. Never build a `WorkspaceRef` by hand.

**`/upload/presign` opens the object** — PENDING, `source` fixed to `USER_UPLOAD_SOURCE` and not a
request field — then signs a PUT for the location the catalogue stored. It answers 201 with
`{upload_url, expires_in, s3_key, ref}`, the only response in the flow that exposes a storage path.
The object is opened *before* the URL is signed, so a signing failure leaves an inert PENDING
object rather than a URL for an object nobody knows about.

**`/upload/complete` takes `{id}` and nothing else** (both requests are `extra="forbid"`): it reads
the object scoped to the caller's workspace, HEADs the stored location, and closes it through
`catalogue.complete(..., size=..., require_pending=True)` with the size S3 reports, answering a ref.
Unknown id → 404 (including another workspace's); not a pending upload, or bytes not landed yet →
409; no refusal touches the row. The HEAD runs unlocked and the catalogue re-checks the state under
the row lock, so two racing completions have exactly one winner without holding a row lock across
an S3 call. `require_pending` is opt-in: a producer re-reporting completion stays idempotent by
default. `/complete` never accepts a re-description of the object and never rebuilds its key — the
object's shape and location are whatever presign stored.

A PENDING upload past `XYLEM_UPLOAD_URL_TTL_SECONDS` + `XYLEM_UPLOAD_COMPLETE_GRACE_SECONDS` is
abandoned — the grace exists because S3 checks URL expiry when a PUT starts, not when it finishes.
`complete` refuses it by the clock, so correctness never depends on its status being tidied. The
only lifespan background task is the passthrough tool-refresh warmer; catalogue maintenance is
admin-triggered (as `gc_stale_datasets` is), so nothing moves an abandoned upload to EXPIRED on its
own. If that sweep
is wanted, it is an admin trigger calling `catalogue.expire_pending` — the guarded PENDING →
EXPIRED transition, and the counterpart to `set_expired`, which flags `data_expired` on an object
whose bytes have *gone*. Neither deletes bytes. `table_format_for()` owns the PARQUET-for-STRUCTURED-else-**None** rule, applied at presign:
inheriting `DatasetMetadata`'s ICEBERG default makes the training manifest rewrite the read to
`<location>/data/` and die on FileNotFoundError. The storage key is derived entirely
server-side. The remaining known gap: a minted PUT URL binds only bucket, key and content type, so
it does **not** cap how many bytes a client can write.

Downloads mirror uploads: `GET /datasets/{id}/download` (and its `/object/{id}/download` sibling,
sharing one builder) returns a short-lived presigned GET, so bytes go storage → browser and a
GeoTIFF is never buffered through the API. It is the only way to read a BLOB — `/data` and
`/content` both refuse one with 415. `ResponseContentDisposition` is signed into the URL because
the browser ignores a `download` attribute cross-origin, so the filename and save-as behaviour
can only come from the server. The refusal is 415 for an Iceberg table (a set of files, not one
file), which requires `structure is STRUCTURED` **and** `table_format is ICEBERG` — checking the
format alone would 415 every BLOB, since `table_format` *defaults* to ICEBERG. Treat the URL as a
credential: never log it.

## Lineage

`InvocationService` records every non-introspection call that carries `tool_call_meta` —
persisted or not, failed ones as `FAILED` — into `tool_invocations` / `dataset_lineage` through
`LineageService` over `PostgresLineageStore`; recording is best-effort and logs at ERROR on
failure. `dataset_reads` separately records the objects whose **data** a call handed back (inline
`DATA` rows, or the inputs of a `read_only_hint` tool), not its dataflow inputs.
`POST /lineage/artifact` derives an authored artifact's parents from those reads across the
session's `execution_ids` — never from a caller- or LLM-supplied list — and 404s an artifact not
in the workspace. `GET /lineage/{dataset_id}` returns the bipartite graph.

Edges and reads are FK-bound (`20261026001402`): `(dataset_workspace_id, dataset_id)` →
`dataset_metadata` and `(workspace_id, invocation_id)` → `tool_invocations`, both `ON DELETE
CASCADE`, so deleting a dataset cleans its lineage with no extra code. `dataset_workspace_id` is the
dataset's own workspace — an input may come from a readable workspace — resolved by
`record_invocation` (writing workspace, then readable ones); an id the catalogue holds in none of
them is skipped, not written. A `BEFORE INSERT` trigger fills rows written without
`dataset_workspace_id` from the writing workspace only, and drops a row that workspace does not
hold (it cannot see the caller's readable set, and ids are not globally unique), so a
previous-image pod — mid-rollout or after a `helm rollback` — still records its invocation. `tool_invocations` has no dataset FK: it is the execution audit record and
outlives what a call produced.

## Reference System

`domain/models/references.py` (XML form `<ref accessor="property[population]" format="values">cities</ref>`)
is vestigial: it is exported from `domain.models` but nothing parses or consumes it.

## Configuration

Config classes live in `fangorn.heartwood.models`; timeout defaults come from `fangorn.heartwood.config.TIMEOUTS`
(`FANGORN_TIMEOUT_*`). `XYLEM_POSTGRES_DSN` and `XYLEM_WARDEN_URL` are required. Non-obvious:
`XYLEM_MCP_INVOCATION_TIMEOUT` (300) must exceed the LLM invocation timeout;
`XYLEM_TIMEOUT_KEEP_ALIVE` applies only to `main()` (the chart sets the deployed value);
`XYLEM_ICEBERG_CATALOG_URI` / `_WAREHOUSE` are **both** required to enable Iceberg hydration at
all; `XYLEM_TOOL_SEARCH_EMBEDDINGS_ENABLED` (on by default) false = lexical only, no Bedrock;
`_REGION` has no default — it falls back to `AWS_REGION` / `AWS_DEFAULT_REGION` and startup fails
if none is set; `_MODEL` / `_REGION` / `_DIMS` flip together since dims guards the model's output
width.

## Tests

Unit tests under `tests/` never need a database: they mock their ports, and persistence tests use
fakes of the asyncpg pool/connection to pin the SQL text, placeholder numbering, bound parameters,
transaction use and row mapping. What is the database's — keyset walks against real collation,
the planner picking the covering index, CHECK constraints, row-lock serialisation — belongs in
`packages/tests/integration/components/xylem/`; where no integration test covers it yet, the unit
test module's docstring names it as a known gap.

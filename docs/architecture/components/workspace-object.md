# The Workspace Object

## Why it matters

Datasets, documents, trained models, and deployed capabilities are
**WorkspaceObjects**. They are the universal data currency: tools produce them,
the catalogue stores them, agents reason about them, and the UI renders them.
Saved scripts are workspace-scoped but live in Entmoot's own script store —
they are execution state, not catalogue objects.

The workspace object model solves a fundamental problem: how do you make
heterogeneous data (Parquet tables, Markdown documents, and ML models)
discoverable, correlatable, and workspace-isolated without per-type integration
code?

The answer is two layers of metadata:

- **Dimensions** (closed set) — six correlation axes that enable cross-dataset reasoning without per-pair joins
- **Annotations** (open set) — key-value labels for filtering and faceting that grow without code changes

Together with provenance tracking and a two-tier projection model (canonical object vs. consumer reference), workspace objects give agents enough context to plan analysis without reading raw data.

## The model

```
WorkspaceObject
├── Identity         id, workspace_id, title, description
├── Structure        structure (STRUCTURED|UNSTRUCTURED|BLOB), mime_type, table_format, fill_pattern
├── Location         S3 URI, resolved_table_name (SQL-safe)
├── Dimensions       tabular, spatial, temporal, imagery, model, capability (closed set)
│                    (tabular carries columns [{name, type}] + identity_column)
├── Annotations      [{key, value, metadata}] (open set)
├── Status           PENDING → COLLECTING → PROCESSING → COMPLETE | EMPTY | FAILED
├── Size             Row count (STRUCTURED) or byte size (BLOB/UNSTRUCTURED)
├── Truncation       truncated, row_cap — set when the result stopped at its per-query cap
└── Provenance       source, execution_id, created_at, parent_ids, transformation
```

## Structure types

Every object declares its structural type, which determines what operations are valid:

| Structure | Examples | Queryable | Renderable as |
|-----------|----------|-----------|---------------|
| `STRUCTURED` | Parquet tables, Iceberg tables, GeoJSON features | Yes (DuckDB SQL) | Data table, map, timeline |
| `UNSTRUCTURED` | Markdown documents, code, HTML reports | No | Artifact viewer |
| `BLOB` | PDFs, images, uploaded binaries | No (needs processor) | Download, preview |

### Table format

Structured objects carry a `table_format`:

| Format | Meaning |
|--------|---------|
| `PARQUET` | Static snapshot — written once, read many times |
| `ICEBERG` | Managed table — snapshots, compaction, time travel |

### Fill pattern

How data arrives determines lifecycle expectations:

| Pattern | Meaning |
|---------|---------|
| `SNAPSHOT` | Written once, status reaches COMPLETE |
| `STREAMING` | Continuously receiving data, never COMPLETE (e.g., AIS position feed) |
| `STATIC` | Pre-existing data registered from external source |

## Dimensions (closed set)

Dimensions are correlation axes. Two objects can be cross-referenced if their dimensions overlap. The set is closed — adding a new axis is a code change (subclass `DimensionInfo`, add field to `Dimensions`).

### The six dimensions

| Dimension | Reference frame | Coverage | Column bindings | Overlap rule |
|-----------|----------------|----------|-----------------|--------------|
| **Tabular** | — | Column schema `[{name, type}]` | `identity_column` (stable per-row identity: UUID, OID, fid) | Shared column names (joinable) |
| **Spatial** | CRS (default EPSG:4326) | Bounding box `[minLon, minLat, maxLon, maxLat]` | `geometry_column`, `latitude_column`, `longitude_column` | Bboxes intersect |
| **Temporal** | Timezone (default UTC) | Time range `[start_iso, end_iso]` | `timestamp_column`, `event_time_column` | Ranges intersect |
| **Imagery** | Image frame (pixels, `view_box`) | `width_px`/`height_px`, `color_space`, `band_count`, `resolution_m`, `image_to_spatial` | — | Same `representation` (vector vs raster) |
| **Model** | — | Framework, run_id, experiment_id | — | Same `registered_model_name` |
| **Capability** | — | Endpoint name, model reference | — | Same `name` (lineage) |

Imagery describes an object whose payload is a picture — a rendered SVG map, a
PNG/JPEG export, a GeoTIFF scene, a map tile. It is deliberately narrow:
`mime_type` owns the **encoding**, spatial owns the **CRS and geographic
coverage**, and imagery owns only the **image frame** plus the
`image_to_spatial` affine transform that ties pixels to a CRS (what makes a
raster georeferenced rather than merely tagged with an extent). Temporal
composes alongside for collected imagery. Unlike the other axes it is not a
geographic or temporal correlation axis — overlap answers "same kind of
picture?", so a consumer does not try to resample vector geometry or diff an
SVG against a GeoTIFF. Raster-only fields (`band_count`, `resolution_m`) are
rejected on vector imagery, and every field is a persisted hint because image
geometry is not recoverable from the stored bytes by the catalogue.

Tabular owns the structural metadata intrinsic to any table of rows: the
column schema and the row identity. Spatial and temporal compose alongside
it — they *reference* columns (`geometry_column`, `timestamp_column`), but
the schema itself and the per-row identity belong to the table. Producers
declare identity at ingestion (ESRI's OID field, OGC's feature id, STAC's
item id); transformers carry it forward when the column survives the
transformation — there is no consumer-side column-name sniffing.

A dimension is a claim of known context: `columns` is mandatory (an object
either IS tabular or does not carry the axis), while `identity_column` is
optional (`str | None`). Structured data whose producer cannot name a row
identity (aggregations, unions, multi-dataset joins) is still tabular — it
carries the column schema — but lacks a row key; its map features get
deterministic offset ids rather than row identities. The object's own
identity is `WorkspaceObject.id` — that never depends on any dimension.

### Propagation

Each dimension owns how it propagates onto a transform output via
`DimensionInfo.propagate(output_columns)` — a per-axis check that the
declared property held through the transformation. Spatial keeps its
geometry binding independently of the lat/lon pair, which drops
atomically; model, capability and imagery never propagate (a transform of
a model's output is a table, not the trained artifact, the endpoint, or
the rendered picture — any operation producing new imagery re-declares
the axis for the image it actually produced).
Tabular never propagates as an instance: the axis re-forms **whole at
the persist boundary**, where the written schema is finally known —
storage combines it with the surviving identity
(`TabularInfo.surviving_identity`) or forms no axis at all. Tools pass
their input's dimensions raw (`base_dimensions=dataset.dimensions`);
`build_dimensions`/`finalize_dimensions` in roots storage are the one
place propagation runs. Dense fields (extent, time_range) never
propagate — recomputed from the written data.

### Hint/Dense split

Not all dimensional metadata belongs in the catalogue:

- **Hint fields** (annotated with `Hint`) — lightweight structural identifiers (column names, CRS). Persisted in Xylem's Postgres JSONB. Used for fast catalogue queries and UI viewport filtering.
- **Dense fields** — expensive data-derived metadata (extents, metrics, training parameters). Sourced on-demand from Iceberg table properties, MLflow, or KServe. Never stored in the catalogue.

`dimensions.to_hints()` strips dense fields, returning only the lightweight shape for persistence. This keeps catalogue queries fast while dense metadata arrives on-demand when rendering or executing. Tabular's fields (`columns` and `identity_column`) are both hints, so the persisted form carries the full schema — hydration then refreshes `columns` from the live Iceberg schema on detail reads.

### Mutable vs. immutable

Some dimension fields can be updated after creation:

- **Immutable** (default) — set by the producer at creation time. Protected from mutation. Example: `crs`, `geometry_column`, `framework`.
- **Mutable** (annotated with `Mutable`) — can be patched via the dimension PATCH endpoint.

Attempting to PATCH an immutable field to a different value returns 422 listing the field names.

A PATCH can't add a dimension the object lacks, with one exception: naming
`temporal.timestamp_column` declares the time column and adds the temporal
dimension if it's missing. Producers rarely declare one, so the Timeline lets
a user with a write grant save the column it is showing. Viewing needs no
write: without a declared column the Timeline uses the user's pick or the
first time-like column as view state. The column must exist in the object's
tabular schema (422 otherwise).

### Computed capabilities

Objects expose boolean properties derived from dimensions:

| Property | Meaning |
|----------|---------|
| `is_spatial` | Has SpatialInfo — can be rendered on a map |
| `is_temporal` | Has TemporalInfo — can be shown on a timeline |
| `is_model` | Has ModelInfo — is a trained ML artifact |
| `is_capability` | Has CapabilityInfo — is a deployed inference endpoint |
| `is_queryable` | Structure is STRUCTURED — can be queried with SQL |
| `is_managed` | Table format is ICEBERG — has snapshots and compaction |
| `is_streaming` | Fill pattern is STREAMING — never reaches COMPLETE |
| `is_processable` | Structure is BLOB — needs a processor to extract content |

The UI uses these to filter which objects appear in each viewport (map shows `is_spatial`, timeline shows `is_temporal`, etc.).

## Annotations (open set)

Annotations are object-level key-value metadata for filtering and faceting. Unlike dimensions, the set is open — new keys appear when new enrichment agents are written. No code changes required.

```python
Annotation(key="tag", value="maritime")
Annotation(key="label", value="high-confidence")
Annotation(key="user:priority", value="urgent")
Annotation(key="system:entity_count", value="42", metadata={"extractor": "ner-v3"})
```

### Namespaces

Keys are namespaced by convention (prefix before first `:`):

| Namespace | Mutable | Owner |
|-----------|---------|-------|
| `tag` | Yes | Users and agents — classification labels |
| `label` | Yes | Users and agents — display labels |
| `user` | Yes | User preferences and notes |
| `system` | No | Platform-managed metadata (entity counts, extraction results) |

The UI builds faceted navigation from annotations. Agents use them to filter relevant objects without reading data.

## Provenance

Every object carries its creation context:

| Field | Purpose |
|-------|---------|
| `source` | Origin identifier: `roots-geospatial-esri`, `user-upload`, `flink-ais`, `agent-generated` |
| `execution_id` | Links to Warden's audit trail |
| `created_at` | ISO 8601 creation timestamp |
| `parent_ids` | IDs of parent objects this was derived from |
| `transformation` | How parents became this object: `spatial_join`, `buffer_500m`, `filter_by_type` |

Provenance enables lineage queries without the audit service: every object can answer "I was created by applying X to [parents]."

## WorkspaceRef — the consumer projection

Agents and UI components don't need the full object (S3 location is a transport concern). `WorkspaceRef` is a deliberate projection that carries:

- Identity, structure, schema, dimensions, annotations, size
- `truncated` and `row_cap` when the result stopped at its per-query row cap
- `table_name` for SQL queries
- `parent_dataset_ids` for lineage context
- `context` property — an LLM-readable text summary of all the above

What it deliberately **excludes**:

- S3 location (transport layer, not agent concern)
- Workspace ID (already in request context)
- Status and provenance details (unnecessary for most consumers)

### The context property

WorkspaceRef generates an LLM-readable summary for agent consumption:

```
[obj-123] Vessel Positions (AIS)
  table: vessel_positions_ais (ICEBERG)
  capabilities: spatial, temporal, queryable, managed, streaming
  columns: mmsi:int64, lat:float64, lon:float64, timestamp:timestamp
  identity: mmsi
  dimensions: tabular(4 cols, id=mmsi), spatial(EPSG:4326, extent=[-180,-90,180,90]), temporal(UTC, 2024-01-01/2024-12-31)
  tag: maritime
  derived_from: obj-001, obj-002
```

This is what agents see when they inspect workspace contents — enough to plan analysis without fetching raw data.

## How it flows through the system

```
Producer (Roots tool)
  → Writes data to S3
  → Returns WorkspaceObject metadata to Xylem

Xylem (Catalogue)
  → Stores full object in Postgres
  → Persists dimensions.to_hints() in JSONB for fast queries
  → Indexes annotations for faceted search

Agent (Entmoot)
  → Receives WorkspaceRef projections from Xylem
  → Uses .context for planning
  → References by ID when invoking tools

UI
  → Queries catalogue for workspace objects
  → Filters by computed capabilities (is_spatial, is_temporal, etc.)
  → Renders in appropriate viewport
  → Displays annotations as faceted navigation

Lineage
  → parent_ids link objects into a DAG
  → transformation labels explain edges
  → Xylem's LineageService traverses the graph
```

# Iceberg-native storage

Migrating all dataset persistence from Hive-partitioned Parquet to Apache Iceberg, replacing the Python streaming consumer with Flink, and restructuring Xylem to use the Iceberg catalog as the authoritative source of data metadata.

| Field | Value |
|-------|-------|
| **Status** | In progress — dual-format read/write operational, Flink streaming planned |
| **Component** | Heartwood, Xylem, Roots, Infrastructure, Flink |
| **Branch** | `feature/iceberg-migration` |

## Problem

The platform maintains two parallel storage paths. Roots servers write Parquet files to S3 via `DatasetStorage`, while Analytics and the streaming sink write Iceberg tables via `IcebergStorage`. Xylem's query engine dispatches between `read_parquet()` and `iceberg_scan()` based on location string heuristics. This creates five problems:

1. **No ACID guarantees on writes.** A roots server paginating 50K ESRI features writes individual Parquet files to S3. A crash mid-pagination leaves orphaned partial files with no rollback, atomicity, or isolation.

2. **Stale metadata.** Xylem stores dataset metadata (row count, schema, extent) in PostgreSQL as a JSONB snapshot captured at write time. Row counts are set once and never updated. Schema is inferred at query time.

3. **Complex query resolution.** The read path includes hand-rolled glob narrowing (`_narrow_hive_glob`), a partition resolver that pre-enumerates S3 prefixes, and heuristic format detection. This machinery compensates for Hive partitioning's lack of metadata. Iceberg handles all of it via manifest files.

4. **Small-file accumulation at scale.** The AIS streaming sink writes ~2.5 MB files per batch, producing ~350 files/day. After weeks of streaming, the AIS table accumulated 5,278 manifest files, causing DuckDB workers to crash on every query. A manual compaction script exists, but per-table CronJob compaction does not scale to multiple topics at higher ingest rates.

5. **No time-travel or schema evolution.** Parquet files are immutable blobs. Adding columns to a streaming dataset requires rewriting all existing files.

## Goals

- Every roots server writes Iceberg tables, gaining ACID appends during pagination
- Streaming ingest via Flink produces well-sized files with exactly-once delivery, eliminating compaction as a separate concern
- Xylem delegates data metadata to the Iceberg catalog instead of caching it in PostgreSQL
- The query path simplifies to `iceberg_scan()` with no glob machinery
- All tables use Iceberg format v3 for native geospatial type support
- Existing Parquet datasets are migrated, then the Parquet code paths are removed

## Non-goals

- Changing how Xylem tracks lifecycle state (status, progress, error) — this remains in PostgreSQL
- Replacing full-text search on dataset title/description — this remains a PostgreSQL tsvector index
- Supporting non-S3 storage backends for Iceberg

## Architecture

### Before

```mermaid
graph LR
    subgraph roots ["Roots servers"]
        esri["ESRI"]
        ogc["OGC"]
        gdelt["GDELT"]
        loc["Location"]
        geo["Geospatial"]
        analytics["Analytics"]
    end

    subgraph streaming ["Streaming"]
        kafkasink["Python consumer"]
    end

    subgraph storage ["Storage"]
        s3parquet[("S3 Parquet files")]
        s3iceberg[("S3 Iceberg tables")]
        pg[("PostgreSQL JSONB")]
    end

    subgraph xylem ["Xylem"]
        gw["Gateway"]
        qe["Query engine"]
    end

    esri -->|"write_parquet"| s3parquet
    ogc -->|"write_parquet"| s3parquet
    gdelt -->|"write_parquet"| s3parquet
    loc -->|"write_parquet"| s3parquet
    geo -->|"write_parquet"| s3parquet
    analytics -->|"DatasetStorage"| s3parquet
    analytics -->|"IcebergStorage"| s3iceberg
    kafkasink -->|"PyIceberg"| s3iceberg

    gw -->|"register metadata"| pg
    qe -->|"read_parquet"| s3parquet
    qe -->|"iceberg_scan"| s3iceberg

    style esri fill:#FED7AA,color:#000
    style ogc fill:#FED7AA,color:#000
    style gdelt fill:#FED7AA,color:#000
    style loc fill:#FED7AA,color:#000
    style geo fill:#FED7AA,color:#000
    style analytics fill:#FED7AA,color:#000
    style kafkasink fill:#DDD6FE,color:#000
    style gw fill:#BBF7D0,color:#000
    style qe fill:#BBF7D0,color:#000
```

Roots servers write loose Parquet. The gateway caches a full metadata snapshot in PostgreSQL. The query engine detects format from location strings and applies glob narrowing for Hive partitions. The Python Kafka consumer writes small Iceberg files that accumulate without compaction.

### After

```mermaid
graph LR
    subgraph roots ["Roots servers"]
        esri["ESRI"]
        ogc["OGC"]
        gdelt["GDELT"]
        loc["Location"]
        geo["Geospatial"]
        analytics["Analytics"]
    end

    subgraph streaming ["Flink (Kubernetes Operator)"]
        op["FlinkDeployment CRD"]
        ais["AIS job"]
        topicb["Topic B job"]
    end

    subgraph storage ["Storage"]
        s3[("S3 Iceberg warehouse")]
        catalog[("PostgreSQL Iceberg catalog")]
        pg[("PostgreSQL orchestration")]
        checkpoints[("S3 checkpoints")]
    end

    subgraph xylem ["Xylem"]
        gw["Gateway"]
        qe["Query engine"]
    end

    esri -->|"IcebergStorage"| s3
    ogc -->|"IcebergStorage"| s3
    gdelt -->|"IcebergStorage"| s3
    loc -->|"IcebergStorage"| s3
    geo -->|"IcebergStorage"| s3
    analytics -->|"IcebergStorage"| s3

    ais -->|"Iceberg sink"| s3
    topicb -->|"Iceberg sink"| s3
    ais -->|"checkpoint"| checkpoints
    op -.->|"manages"| ais
    op -.->|"manages"| topicb

    esri -.->|"table properties"| catalog
    ais -.->|"catalog commits"| catalog
    gw -->|"lifecycle"| pg
    gw -->|"resolve table"| catalog
    qe -->|"iceberg_scan"| s3

    style esri fill:#FED7AA,color:#000
    style ogc fill:#FED7AA,color:#000
    style gdelt fill:#FED7AA,color:#000
    style loc fill:#FED7AA,color:#000
    style geo fill:#FED7AA,color:#000
    style analytics fill:#FED7AA,color:#000
    style ais fill:#DDD6FE,color:#000
    style topicb fill:#DDD6FE,color:#000
    style op fill:#BFDBFE,color:#000
    style gw fill:#BBF7D0,color:#000
    style qe fill:#BBF7D0,color:#000
```

All roots servers write through `IcebergStorage`. Streaming ingest is managed by the Flink Kubernetes Operator — one `FlinkDeployment` CR per Kafka topic with checkpoint-coordinated Iceberg commits. The Iceberg SqlCatalog (PostgreSQL-backed) is the source of truth for data metadata. Xylem PostgreSQL shrinks to lifecycle tracking, provenance, and search.

## Design

### Format version 3

All tables use Iceberg format v3 (finalized in Apache Iceberg 1.7+). v3 introduces native geospatial types — `geometry` and `geography` — with embedded CRS metadata and spatial indexing support via manifest-level geometry statistics:

| Concern | v2 | v3 |
|---------|----|----|
| Geometry storage | WKT strings in `STRING` columns | Native `geometry(crs)` type with binary encoding |
| Spatial filtering | Full scan then `ST_GeomFromText()` + filter | Manifest-level bounding box pruning |
| CRS metadata | Table properties (`fangorn.crs`) | Embedded in column type definition |
| Coordinate validation | Application-level | Type-level — invalid geometries rejected at write |
| DuckDB reads | `ST_GeomFromText(col)` on every query | Direct geometry column reads (pending extension support) |

New tables are created with `'format-version' = '3'`. Existing v2 tables are upgraded during migration via property update + data rewrite to convert WKT columns to native geometry. Until DuckDB's Iceberg extension supports v3 geometry reads, the WKT fallback path remains functional.

### Catalog model

**Shared catalog.** All roots servers, Xylem, and Flink connect to the same Iceberg catalog backed by PostgreSQL. The catalog uses a dedicated schema (`iceberg_catalog`) in the existing `fangorn` database — no new infrastructure required. Flink uses the JDBC catalog interface; Python services use PyIceberg's `SqlCatalog`. Both are interoperable, reading and writing the same `iceberg_tables` and `iceberg_namespace_properties` tables.

**Namespace model.** Workspaces map to Iceberg namespaces. Each dataset becomes a table within its workspace:

```
Namespace:  ws_{workspace_id}
Table:      ws_{workspace_id}.{source}_{dataset_id}
Location:   s3://{warehouse}/ws_{workspace_id}/{source}_{dataset_id}/
```

Streaming tables use their own namespace (e.g., `ais.positions`).

**Table properties.** Descriptive and spatial metadata moves from Xylem JSONB to Iceberg table properties, set at write time:

| Property | Example | Purpose |
|----------|---------|---------|
| `fangorn.title` | `"GDELT events near Kyiv"` | Human-readable name |
| `fangorn.description` | `"Events within 50km..."` | Dataset description |
| `fangorn.source` | `"roots-gdelt"` | Origin server |
| `fangorn.type` | `"SPATIAL"` | Dataset type enum |
| `fangorn.crs` | `"EPSG:4326"` | Coordinate reference system |
| `fangorn.extent` | `"[-122.5,37.7,-122.3,37.8]"` | Bounding box |
| `fangorn.geometry_column` | `"geometry"` | Geometry column name |
| `fangorn.fill_pattern` | `"snapshot"` | Data arrival pattern |
| `fangorn.created_at` | `"2026-04-06T12:00:00Z"` | Creation timestamp |

### IcebergStorage

`IcebergStorage` (`roots/common/iceberg.py`) is the sole write interface for all roots servers, replacing `DatasetStorage`. It provides two write modes:

| Mode | Methods | Use case |
|------|---------|----------|
| Single-shot | `persist_and_respond()` | Non-paginated results (GDELT, Location, computed analytics) |
| Incremental | `begin_incremental()` → `append_page()` → `finalize_incremental()` | Paginated APIs (ESRI, OGC WFS) — writes each page directly, no memory accumulation |

Both modes write through PyIceberg with ACID semantics. Geometry columns are serialized to WKT strings (v2 limitation, eliminated by v3). Table properties are set on write. After each commit, DuckDB compatibility shims (`version-hint.text`, `v{N}.metadata.json`) are written to S3 as a safety net alongside `unsafe_enable_version_guessing`.

**Configuration** is injected by Helm — when `iceberg.enabled = true`, every MCP server pod receives `{PREFIX}ICEBERG_CATALOG_URI` (PostgreSQL DSN from the database secret) and `{PREFIX}ICEBERG_WAREHOUSE` (S3 warehouse root).

### Query path

`build_read_expr()` (`heartwood/duckdb/queries.py`) is the central read dispatcher used by Xylem, roots-analytics, and Entmoot. It inspects the dataset location and routes to the appropriate reader:

- Locations ending in `.parquet` or containing glob wildcards → `build_read_parquet_expr()` with Hive glob narrowing
- All other locations → `build_iceberg_scan_expr()` emitting `iceberg_scan('s3://...')`

Callers pass a location string; format dispatch is transparent. Once all datasets are migrated to Iceberg, the dispatcher simplifies to a single `iceberg_scan()` call and the Parquet machinery is removed.

**Geometry encoding detection.** Parquet stores geometry as native `GEOMETRY` binary (DuckDB spatial extension). Iceberg stores geometry as `VARCHAR` containing WKT, GeoJSON, or WKB hex. Xylem's `_geom_parse_expr()` samples the first non-null value and detects encoding:

| Pattern | Encoding | Cast |
|---------|----------|------|
| `{` prefix | GeoJSON | `ST_GeomFromGeoJSON(geometry)` |
| All hex chars | WKB hex | `ST_GeomFromHEXWKB(geometry)` |
| Otherwise | WKT | `ST_GeomFromText(geometry)` |

The appropriate cast is injected into the SQL once per query. This detection is eliminated by v3 native geometry types.

**Dataset argument re-resolution.** `_resolve_dataset_arguments()` in the gateway always re-resolves dataset locations from the registry before passing them to roots servers. The agent references datasets by ID; the actual S3 location is looked up from Xylem's metadata store, blocking LLM-hallucinated URIs.

### Xylem metadata split

The `DatasetMeta` model splits into two concerns:

**Orchestration (Xylem PostgreSQL)** — mutable lifecycle state:

| Field | Purpose |
|-------|---------|
| `workspace_id` / `dataset_id` | Identity (PK) |
| `table_name` | Iceberg table identifier (replaces `location`) |
| `status` | Lifecycle state machine |
| `progress` / `progress_message` | Collection progress tracking |
| `execution_id` / `agent_id` | Audit trail and provenance |
| `parent_dataset_ids` | Lineage graph |
| `title` / `description` / `source` | Cached for full-text search |

**Data metadata (Iceberg catalog)** — authoritative, derived on read:

| Field | Source |
|-------|--------|
| `location` | `table.location()` |
| `size` | `snapshot.summary["total-records"]` |
| `schema` | `table.schema()` |
| `extent` / `crs` | Table properties |
| Partition spec / snapshot history | `table.spec()` / `table.history()` |

The gateway registration flow becomes lighter: store `table_name` + lifecycle state, cache title/description for search. Data metadata is hydrated from the catalog on demand. List endpoints return orchestration fields immediately; detail endpoints hydrate from the catalog.

**Document datasets** (markdown, images, code) are not tabular and remain as S3 blobs via `ArtifactStorage`.

### Flink streaming ingest

NOTE: The Keplr integration has been removed. This section described a planned Flink replacement for the Python streaming sink. The streaming ingest architecture remains valid for future data sources.

The Python streaming sink consumer was to be replaced by Flink-managed streaming jobs. Each Kafka topic maps to an independent `FlinkDeployment` CR managed by the Flink Kubernetes Operator, giving independent failure domains, scaling, and savepoints.

**Flink Kubernetes Operator** installs into `fangorn-infrastructure` alongside existing operators. For local dev: `make flink-operator`. For AWS: chart mirrored to ECR, deployed via Flux.

**PyFlink with DataStream API.** Jobs are written in Python — DataStream API for source consumption and transformation, Table API for Iceberg sink registration:

```
KafkaSource (DataStream API)
    → parse / transform (DataStream map)
    → convert to Table (StreamTableEnvironment.from_data_stream)
    → INSERT INTO iceberg_catalog.namespace.table (Table API)
```

The DataStream API supports complex transforms (windowed aggregations, enrichment joins, deduplication) needed as the platform expands beyond simple ingest.

The Flink image bundles connector JARs:

| JAR | Purpose |
|-----|---------|
| `iceberg-flink-runtime-1.20` | Iceberg Flink connector (sink + catalog) |
| `flink-sql-connector-kafka` | Kafka source connector |
| `flink-s3-fs-hadoop` | S3 filesystem for checkpoints and Iceberg writes |
| `postgresql` JDBC driver | Iceberg JDBC catalog |

**Checkpointing and exactly-once delivery.** Flink checkpointing coordinates exactly-once writes to Iceberg:

1. Flink periodically snapshots the entire job state — Kafka consumer offsets, in-flight records, pending Iceberg data files — and persists it to S3.
2. The Iceberg sink commits data files atomically when the checkpoint completes. No partial commits are visible to readers.
3. On crash, the job restarts from the last checkpoint. Kafka replays from saved offsets, but since the Iceberg commit only happened at the checkpoint boundary, no data is double-committed.

**Checkpoint interval = 2 minutes:**

| Concern | Effect |
|---------|--------|
| File sizes | Data accumulates for 2 min before flush — fewer, larger files |
| Data visibility | New data queryable ~2 min after ingestion |
| Recovery window | At most 2 min of Kafka messages replayed |
| Overhead | Lightweight S3 snapshots — minimal state (offsets + pending files) |

Configuration:

```yaml
execution.checkpointing.interval: "120000"        # 2 minutes
execution.checkpointing.mode: EXACTLY_ONCE
execution.checkpointing.timeout: "180000"          # 3 min
execution.checkpointing.min-pause: "30000"         # 30s between checkpoints
execution.checkpointing.max-concurrent-checkpoints: "1"
execution.checkpointing.externalized-checkpoint-retention: RETAIN_ON_CANCELLATION
state.backend.type: hashmap                        # Small state — offsets only
```

The state backend uses `hashmap` (in-memory) because the sink maintains minimal state — consumer group offsets and a pending file list. No RocksDB needed.

**Incremental compaction.** The Iceberg Flink sink targets well-sized files:

```yaml
write.target-file-size-bytes: "268435456"          # 256 MB
write.distribution-mode: hash
```

With 2-minute checkpoints, the sink naturally produces fewer, larger files. For long-running tables, Iceberg maintenance actions provide an additional layer: snapshot expiration bounds metadata growth, and `rewrite_data_files` merges residual small files. This replaces the manual compaction script and CronJob.

**Catalog compatibility.** Flink's JDBC catalog and PyIceberg's `SqlCatalog` both point at the same PostgreSQL `iceberg_catalog` schema. Same tables, same namespace model, fully interoperable. DuckDB connections use `unsafe_enable_version_guessing = true` to read Iceberg metadata from any writer without compatibility shims.

## Implementation status

The system currently operates in a dual-format state. The Iceberg path is functional end-to-end — roots servers write Iceberg tables, Xylem queries them, Entmoot agents use them — but the Parquet path has not been removed. This section documents what is built and what remains.

### Completed

**Heartwood DuckDB layer.** `build_read_expr()` dispatches between Parquet and Iceberg based on location strings. The DuckDB pool loads the `iceberg` extension and sets `unsafe_enable_version_guessing = true` on all connections. The Docker image pre-installs the iceberg extension alongside spatial, httpfs, aws, and h3.

**IcebergStorage.** Full implementation in `roots/common/iceberg.py` (459 lines) with single-shot writes, incremental pagination, geometry-to-WKT serialization, null-type handling, and DuckDB compatibility shims. Drop-in replacement for `DatasetStorage` — same method signatures, same return types.

**Xylem read path.** Dataset data, Arrow, and schema endpoints detect geometry encoding (WKT vs GeoJSON vs WKB hex) in Iceberg `VARCHAR` columns and inject the appropriate `ST_GeomFrom*` cast. `_resolve_dataset_arguments()` re-resolves all dataset locations from the registry, blocking hallucinated URIs.

**Roots analytics.** The inspection service uses `build_read_expr()` for all dataset reads. `RunSQLQuery`, `DescribeDataset`, `SampleDataset`, and other analytics tools work transparently against both formats.

**Streaming Iceberg Sink (removed).** Python Kafka consumer that consumed AIS position messages via SCRAM-SHA-512, batched 250K messages, and wrote to Iceberg via PyIceberg with at-least-once delivery. Removed along with the Keplr integration.

**Infrastructure.** Helm `_helpers.tpl` injects `ICEBERG_CATALOG_URI` and `ICEBERG_WAREHOUSE` into MCP server pods when `iceberg.enabled = true`.

**Migration scripts.** `scripts/hive_to_iceberg.py` converts Hive-partitioned Parquet to Iceberg tables. `scripts/compact-iceberg-ais.py` merges small streaming files into ~2.5 GB files (validated against 332M+ rows, compacted from 5,278 manifests to 1).

**Flink infrastructure (scaffolded).** PyFlink Dockerfile with connector JARs, AIS ingest job (`packages/services/flink-iceberg/jobs/ais_ingest.py`), `FlinkDeployment` Helm template, Flink Operator Makefile target and mirror-charts entry, `flinkStreaming` values section.

### Tests

| Test | Coverage |
|------|----------|
| `src/roots/tests/common/test_iceberg_storage.py` | Single-shot write, incremental pagination, schema inference, geometry serialization, empty results |
| `src/heartwood/tests/duckdb/test_partition_resolver.py` | Hive partition resolution (pre-migration path) |
| `src/heartwood/tests/duckdb/test_partition_index.py` | S3 prefix enumeration for partition index |
| `src/xylem/tests/api/test_datasets.py` | Dataset endpoints with Iceberg locations, geometry encoding detection |

### Remaining work

| Item | Phase |
|------|-------|
| Validate and deploy Flink AIS ingest, shadow-test against Python consumer | 0 |
| Cut over AIS streaming from Python consumer to Flink | 0 |
| Wire `IcebergStorage` in all roots servers (currently only Analytics) | 1 |
| Promote Iceberg config to base roots config, remove `DatasetStorage` conditional | 1 |
| Add `table_name` to `DatasetMeta`, hydrate data metadata from catalog on read | 2 |
| Simplify gateway registration to pointer + lifecycle | 2 |
| Migrate existing Parquet datasets via `hive_to_iceberg.py` | 3 |
| Remove Parquet code paths (glob narrowing, partition resolver, format detection) | 3 |
| Upgrade v2 tables to v3, rewrite WKT columns to native geometry | 3 |

## Migration plan

### Phase 0: Flink streaming ingest

Replace the Python streaming sink with Flink-managed streaming jobs. (NOTE: Keplr integration has been removed; this phase is superseded.)

1. Install Flink Kubernetes Operator into `fangorn-infrastructure`
2. Build PyFlink Docker image with Iceberg, Kafka, and S3 connector JARs
3. Deploy `FlinkDeployment` CR for AIS ingest job
4. Validate exactly-once delivery: checkpoint recovery, no duplicate rows, no data loss
5. Shadow-test: run Flink alongside the Python consumer writing to a separate table
6. Cut over: disable Python consumer, point AIS table to Flink-managed table
7. Remove streaming sink deployment and compaction scripts

**Validation:** Row counts match over a 24-hour shadow period. Query latency equal or better. Checkpoint recovery produces no duplicates.

### Phase 1: all roots servers write Iceberg

Switch every roots server from `DatasetStorage` to `IcebergStorage`.

1. Promote `iceberg_catalog_uri` and `iceberg_warehouse` to base roots config
2. Wire `IcebergStorage` in each server's `create_app()`
3. Remove `DatasetStorage` conditional — Iceberg is the only write path
4. Enable Iceberg env vars for all server pods in Helm values
5. Update `WorkspaceOutput` to include `table_name`

This is additive — both Parquet and Iceberg datasets remain queryable.

**Validation:** Integration tests pass with all servers writing Iceberg. Existing Parquet datasets readable.

### Phase 2: lean Xylem metadata

Restructure Xylem to use the Iceberg catalog as the data metadata source.

1. Add `table_name` to `DatasetMeta`, deprecate `location` as stored field
2. Gateway stores pointer + lifecycle, not full JSONB
3. Detail endpoint hydrates from catalog; list endpoint defers hydration
4. Query resolution: `table_name` → `catalog.load_table()` → `table.location()` → `iceberg_scan()`
5. Remove `S3ObjectHandler` write path — gateway fallback uses `IcebergStorage`

**Validation:** All REST and MCP endpoints return identical responses. Query results match.

### Phase 3: migrate existing data and remove Parquet path

Convert existing Parquet datasets and remove dual-format support.

1. Run `hive_to_iceberg.py` against each workspace's Parquet datasets
2. Update `dataset_metadata` rows: set `table_name`, clear `location`
3. Upgrade v2 tables to v3, rewrite WKT columns to native geometry
4. Remove: `_narrow_hive_glob()`, `_is_parquet_location()`, `build_read_parquet_expr()`, `PartitionResolver`, `ParquetStorageMixin`, `DatasetStorage`
5. Simplify `build_read_expr()` to a single `iceberg_scan()` call
6. Delete orphaned S3 Parquet files after confirming row count parity

**Validation:** No references to `read_parquet` in application code. All integration tests pass against Iceberg-only storage.

## Risks and mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| Small-file proliferation | Query performance degrades as file count grows | Flink checkpoint-coordinated writes produce well-sized files. Iceberg maintenance handles residual fragmentation. Lightweight roots pulls produce few files. Monitor via `table.inspect.files()`. |
| Flink operational overhead | New infrastructure to manage | Flink Kubernetes Operator handles lifecycle. Single CRD per job. Checkpoints on S3 (no new infra). Shadow-mode validation before cutover. |
| Catalog contention | All services share one PostgreSQL catalog | PyIceberg SqlCatalog uses row-level locking per table. Different services write different tables. Monitor connection pool and lock waits. |
| N+1 catalog lookups | Hydrating metadata for 100 datasets means 100 `load_table()` calls | Defer hydration on list endpoints. Hydrate on detail view only. Cache table metadata with short TTL. |
| DuckDB Iceberg extension gaps | `iceberg_scan()` may not support all query patterns | DuckDB 1.5+ iceberg extension is mature. Test spatial queries, joins, and aggregations. Fall back to PyArrow reads if patterns fail. |
| Migration failures on large datasets | `hive_to_iceberg.py` could fail mid-migration | Run per-workspace. Parquet path remains until Phase 3 cleanup. Verify row counts before deleting files. |
| Geometry WKT overhead (v2 only) | WKT strings are larger than binary geometry | v3 native types eliminate this. WKT fallback remains functional during transition. Monitor DuckDB v3 extension support upstream. |

## Related documentation

- Dataset lifecycle
- Query engine
- Datastore
- Storage
- Creating MCP tools

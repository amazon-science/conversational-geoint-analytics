# Data Services (Spark)

Batch maintenance jobs live in `packages/services/`. These are not part of the core platform runtime — they handle Iceberg table maintenance that keeps workspace objects queryable.

## Spark — Iceberg Maintenance (`spark-iceberg/`)

PySpark job that performs Iceberg table maintenance: compaction, snapshot expiry, orphan cleanup, and manifest rewriting.

### Modes

| Mode | Schedule | Operations |
|------|----------|------------|
| `full` | Every 6 hours | `rewrite_data_files` → `expire_snapshots` → `remove_orphan_files` → `rewrite_manifests` |
| `manifests` | Hourly | `rewrite_manifests` only (keeps manifest fan-out low between full runs) |

### Configuration (environment variables)

| Variable | Purpose |
|----------|---------|
| `ICEBERG_CATALOG_URI` | JDBC URI or PostgreSQL DSN |
| `ICEBERG_WAREHOUSE` | S3 warehouse URI |
| `ICEBERG_TABLES` | Comma-separated table identifiers |
| `COMPACT_MODE` | `full` or `manifests` |
| `TARGET_FILE_SIZE_BYTES` | Target data file size after rewrite (default: 256 MB) |
| `MIN_FILE_SIZE_BYTES` | Files below this are rewrite candidates (default: 64 MB) |
| `SNAPSHOT_RETAIN_NUM` | Snapshots to retain (default: 10) |
| `SNAPSHOT_MAX_AGE_HOURS` | Max snapshot age (default: 24h) |
| `ORPHAN_RETENTION_HOURS` | Orphan deletion threshold (default: 48h) |
| `AWS_ENDPOINT_URL_S3` | S3-compatible endpoint for S3FileIO and S3A, which then address buckets by path (default: unset, AWS S3) |
| `S3A_CREDENTIALS_PROVIDER` | S3A's credentials provider class (default: the AWS SDK default chain, `software.amazon.awssdk.auth.credentials.DefaultCredentialsProvider`) |

### Deployment

Deployed as two `ScheduledSparkApplication` CRs via `spark-compaction.yaml` (disabled by default). Uses the `fangorn-spark` Docker image with PySpark 4.x.

## How these feed the platform

1. Spark keeps Iceberg tables compact and performant
2. Xylem's DuckDB engine queries these tables via `iceberg_scan()`
3. Objects in the catalogue reference Iceberg table locations
4. Agents query the data through Xylem's MCP tools — the maintenance pipeline is invisible to them

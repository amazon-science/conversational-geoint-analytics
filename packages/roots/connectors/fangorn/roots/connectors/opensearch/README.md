# Generic OpenSearch Connector

A configurable Roots MCP connector that integrates any OpenSearch/Elasticsearch-backed data source into Fangorn. Designed for multi-instance deployment — one codebase, many configurations, each pointing to a different data source.

## Tools Exposed

| Tool | Description |
|------|-------------|
| `Search` | Structured query with type, date, geo, and keyword filters (builds OpenSearch DSL) |
| `LuceneQuery` | Raw Lucene query string execution for power users |
| `DiscoverFields` | Index mapping introspection (field names and types) |

## Architecture

```
User → Entmoot (agent) → Xylem (gateway) → OpenSearch Connector
  → Build OpenSearch DSL from structured params (or pass raw Lucene)
  → Authenticate (pluggable: none, api_key, basic, jwt_kms, oauth2)
  → POST/GET to target OpenSearch API
  → Parse response → Extract geometry → GeoDataFrame
  → Persist to Iceberg/S3 → Return WorkspaceObject to map
```

## Multi-Instance Deployment

Deploy multiple instances by adding entries to `roots.opensearch.servers` in values.yaml. Each instance gets its own pod with different env vars:

```yaml
roots:
  opensearch:
    servers:
      - name: roots-opensearch-alpha
        displayName: "Source Alpha"
        env:
          ROOTS_OPENSEARCH_ENDPOINT_URL: "https://alpha.internal/api"
          ROOTS_OPENSEARCH_AUTH_TYPE: "jwt_kms"
          # ... source-specific config
      - name: roots-opensearch-bravo
        displayName: "Source Bravo"
        env:
          ROOTS_OPENSEARCH_ENDPOINT_URL: "https://bravo.internal/api"
          ROOTS_OPENSEARCH_AUTH_TYPE: "api_key"
          # ... source-specific config
```

## Authentication Providers

| Type | Config | Use Case |
|------|--------|----------|
| `none` | No additional config | Public APIs |
| `api_key` | `ROOTS_OPENSEARCH_API_KEY`, `ROOTS_OPENSEARCH_API_KEY_HEADER` | APIs with static keys |
| `basic` | `ROOTS_OPENSEARCH_AUTH_USERNAME`, `ROOTS_OPENSEARCH_AUTH_PASSWORD` | Basic auth endpoints |
| `jwt_kms` | `ROOTS_OPENSEARCH_KMS_*`, `ROOTS_OPENSEARCH_JWT_*`, `ROOTS_OPENSEARCH_AWS_*` | KMS-signed JWT |
| `oauth2_client_credentials` | `ROOTS_OPENSEARCH_OAUTH2_*` | OAuth2 client credentials flow |

## Configuration

All configuration is via environment variables with the `ROOTS_OPENSEARCH_` prefix.

### Required

| Variable | Description |
|----------|-------------|
| `ROOTS_OPENSEARCH_ENDPOINT_URL` | Base URL of the OpenSearch/ES API |
| `ROOTS_OPENSEARCH_S3_BUCKET` | S3 bucket for dataset persistence (set by the Helm chart) |
| `ROOTS_OPENSEARCH_WARDEN_URL` | Warden service URL (set by the Helm chart) |

### Schema Mapping (per data source — every field defaults)

| Variable | Description | Example |
|----------|-------------|---------|
| `ROOTS_OPENSEARCH_GEO_FIELD` | Dot-path to geometry field | `data.footprint`, `geometry`, `polygons` |
| `ROOTS_OPENSEARCH_TIME_FIELD` | Dot-path to temporal field | `creationDateTime`, `time_start`, `epoch` |
| `ROOTS_OPENSEARCH_TYPE_FIELD` | Dot-path to type/category field | `productType`, `platformNumber` |
| `ROOTS_OPENSEARCH_ID_FIELD` | Dot-path to unique record ID | `productId`, `id` |

### Optional

| Variable | Default | Description |
|----------|---------|-------------|
| `ROOTS_OPENSEARCH_SERVER_NAME` | `roots-connectors-opensearch` | MCP server name (unique per instance) |
| `ROOTS_OPENSEARCH_DISPLAY_NAME` | `OpenSearch Data Source` | Human-readable name in tool descriptions |
| `ROOTS_OPENSEARCH_SEARCH_PATH` | `/metadata` | Path appended to endpoint URL for search |
| `ROOTS_OPENSEARCH_RESPONSE_FORMAT` | `opensearch` | Response parser: `opensearch` or `get_params` |
| `ROOTS_OPENSEARCH_AUTH_TYPE` | `none` | Authentication type |
| `ROOTS_OPENSEARCH_REQUEST_TIMEOUT` | `30` | HTTP timeout in seconds |
| `ROOTS_OPENSEARCH_MAX_RESULTS` | `1000` | Max results per query, and the default and upper bound of the tools' `max_results`. A result landing on it is reported as truncated. Must be ≤ 2000 when `RESPONSE_FORMAT=get_params` — that API answers no more per request, and a ceiling it cannot honour is refused at startup rather than clamped silently. |

## Deployment Steps

### 1. Enable the component

Add your instance to `packages/infrastructure/config/components.yaml`:

```yaml
components:
  roots-opensearch-myinstance: {}
```

### 2. Add server configuration

In `packages/infrastructure/helm/fangorn/values.yaml` under `roots.opensearch.servers`:

```yaml
roots:
  opensearch:
    servers:
      - name: roots-opensearch-myinstance
        displayName: "My Data Source"
        routePath: opensearch-myinstance
        port: 8000
        waitTimeout: 30
        env:
          ROOTS_OPENSEARCH_SERVER_NAME: roots-opensearch-myinstance
          ROOTS_OPENSEARCH_DISPLAY_NAME: "My Data Source"
          ROOTS_OPENSEARCH_HOST: "0.0.0.0"
          ROOTS_OPENSEARCH_PORT: "8000"
          ROOTS_OPENSEARCH_S3_PREFIX: xylem
          ROOTS_OPENSEARCH_ENDPOINT_URL: "https://your-api.internal"
          ROOTS_OPENSEARCH_SEARCH_PATH: "/_search"
          ROOTS_OPENSEARCH_AUTH_TYPE: "jwt_kms"
          ROOTS_OPENSEARCH_RESPONSE_FORMAT: "opensearch"
          ROOTS_OPENSEARCH_GEO_FIELD: "data.footprint"
          ROOTS_OPENSEARCH_TIME_FIELD: "creationDateTime"
          ROOTS_OPENSEARCH_TYPE_FIELD: "productType"
          ROOTS_OPENSEARCH_ID_FIELD: "productId"
          OTEL_SERVICE_NAME: roots-opensearch-myinstance
```

### 3. Deploy

```bash
helm upgrade fangorn packages/infrastructure/helm/fangorn \
  -n fangorn-platform \
  -f packages/infrastructure/helm/fangorn/values.yaml \
  -f packages/infrastructure/config/components.yaml \
  -f packages/infrastructure/clusters/<env>/values.yaml
```

### 4. Inject credentials (if using jwt_kms auth)

```bash
aws sso login --profile <source-account-profile>
kubectl set env deployment/fangorn-roots-opensearch-myinstance -n fangorn-platform \
  ROOTS_OPENSEARCH_AWS_ACCESS_KEY_ID="$(aws configure get aws_access_key_id)" \
  ROOTS_OPENSEARCH_AWS_SECRET_ACCESS_KEY="$(aws configure get aws_secret_access_key)" \
  ROOTS_OPENSEARCH_AWS_SESSION_TOKEN="$(aws configure get aws_session_token)"
```

### 5. Register with Xylem

```bash
TOKEN=$(curl -s -X POST 'http://localhost:8080/realms/fangorn/protocol/openid-connect/token' \
  -d 'grant_type=password&client_id=fangorn-api&client_secret=fangorn-api-secret&username=admin&password=admin' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

curl -s --max-time 60 -X POST 'http://localhost:3000/xylem/api/v1/gateway/servers' \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id":"roots-opensearch-myinstance","name":"My Data Source","tool_group":"data-layers","endpoint":"http://fangorn-roots-opensearch-myinstance:8000/mcp","transport":"streamable-http"}'
```

## Query Examples

### Structured Search (agent builds DSL)

The agent calls the `Search` tool with parameters like:
- `keyword="RADAR"` → Lucene full-text search
- `type_filter="SICD-U"` → exact match on type field
- `date_from="2024-01-01"` → temporal range
- `bbox_min_lon=-107, bbox_min_lat=34, ...` → geographic filter

### Raw Lucene (power user)

The agent calls `LuceneQuery` with:
- `query="platformNumber:12345 AND epoch:[1234567890 TO *]"`
- `query="sensorType:RADAR AND NOT operationalStatus:EXPERIMENTAL"`

## Supported Geometry Formats

The connector auto-detects geometry from the configured `GEO_FIELD`:

- GeoJSON dict: `{"type": "Polygon", "coordinates": [...]}`
- Bounding box array: `[west, south, east, north]`
- Point array: `[lon, lat]`
- Coordinate string (space-separated): `"lat1 lon1 lat2 lon2 ..."`

## Known Issues / Design Decisions

1. **Fresh httpx client per request** — Required for compatibility with API Gateway authorizers that reject persistent connections.
2. **Sync boto3 for JWT/KMS** — `aioboto3` produces incompatible signatures with some authorizers. Uses thread executor.
3. **No aggregation queries by default** — Some backends timeout on aggregations. Can be added per-instance if the backend supports them.
4. **GET-params response format** — Some APIs use GET with query params instead of POST with JSON body. Set `RESPONSE_FORMAT=get_params` for GET-based APIs.

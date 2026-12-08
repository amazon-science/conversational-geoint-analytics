# OGC MCP Server

A Model Context Protocol (MCP) server that provides tools for querying OGC Web Feature Services (WFS). This server enables AI assistants to discover, query, and retrieve geospatial data from WFS endpoints.

## Overview

The OGC MCP Server implements the Model Context Protocol to expose WFS capabilities as tools that can be used by AI assistants. It supports both real WFS endpoints and mock data for testing purposes.

### Key Features

- **WFS Support**: Query OGC Web Feature Services (WFS 1.x and 2.x)
- **Flexible Filtering**: Support for both CQL and XML filter expressions
- **Spatial Queries**: Search within polygons with optional buffering
- **Layer Discovery**: Dynamic layer listing and schema inspection
- **Pagination**: Handle large datasets with automatic pagination
- **Mock Mode**: Built-in mock client for testing without external dependencies
- **Version negotiation**: WFS 1.0.0 / 1.1.0 / 2.0.0 clients selected per service
- **Catalogued results**: Query results are persisted and catalogued through Xylem

## Currently Implemented

### OGC Services Support

The OGC MCP Server currently implements support for **OGC Web Feature Service (WFS)** only. Other OGC services such as Web Map Service (WMS), Web Coverage Service (WCS), and Web Processing Service (WPS) are not yet implemented.

#### Web Feature Service (WFS)

The server provides comprehensive WFS client capabilities with support for multiple protocol versions and query methods:

**Supported WFS Versions:**
- WFS 1.0.0
- WFS 1.1.0
- WFS 2.0.0

**Core WFS Operations:**
- **GetCapabilities**: Automatic discovery of service metadata, available layers, and supported operations
- **DescribeFeatureType**: Retrieve layer schemas to understand available properties and geometry types
- **GetFeature**: Query and retrieve vector features with extensive filtering capabilities

**Query Capabilities:**

The WFS implementation supports sophisticated querying through multiple filter mechanisms:

1. **Filter Encoding Standards**:
   - CQL (Common Query Language) - Text-based filter expressions
   - OGC Filter Encoding (XML) - Standards-compliant XML filter documents
   - Filter format is chosen by probing the endpoint with an always-false
     predicate at query time, not read from `Filter_Capabilities`: a server may
     advertise or accept `cql_filter` yet silently ignore it, which the
     capabilities document cannot distinguish. The probe only ever turns CQL
     *off* — it switches to the XML filter when an always-false predicate still
     matches every feature, and leaves CQL on when it fails or cannot decide
   - WFS 1.0.0 has no `resultType=hits`, so it cannot be probed without
     downloading the whole layer and is not probed at all: it uses
     `ROOTS_OGC_WFS_SUPPORTS_CQL` as configured

2. **Spatial Filtering**:
   - Spatial predicates: BBOX (default), INTERSECTS, WITHIN, CONTAINS,
     DISJOINT — see `ROOTS_OGC_WFS_SPATIAL_PREDICATE` below for why BBOX is the
     default and what its extent semantics cost
   - WKT (Well-Known Text) geometry input in EPSG:4326
   - Automatic coordinate reference system (CRS) transformation
   - Buffer operations on search geometries
   - Geometry validation and preprocessing

3. **Attribute Filtering**:
   - Property comparisons (equals, not equals, less than, greater than)
   - Pattern matching with wildcards
   - Temporal queries using date/time fields
   - Logical operators (AND, OR, NOT) for complex conditions
   - Property comparisons and AND-combinations apply on every probed endpoint
     (so, every endpoint but WFS 1.0.0, where an ignored `cql_filter` is not
     detected and the predicate is not moved into the XML filter);
     wildcards, OR/NOT and functions need an endpoint that honours `cql_filter`
     — where the probe finds one that ignores it, they cannot be expressed in
     the XML fallback (`XMLFilterBuilder.build_attribute_filter` returns `None`)
     and the query fails with a `FilterError` rather than returning an
     unfiltered superset. Rewrite the filter as AND-joined comparisons, or
     fetch the rows and filter them in SQL

4. **Result Management**:
   - Result limiting and pagination
   - Automatic pagination for large datasets
   - Configurable page sizes and maximum feature limits

**Advanced Features:**

- **Layer Plugin System**: Extensible architecture for layer-specific data transformations
  - Ellipse-to-polygon converter for ellipse geometry parameters
  - Custom plugin support for specialized data processing

- **Mock Mode**: Built-in synthetic data generation for testing and development
  - Configurable number of mock features
  - Reproducible random data with seed control
  - No external WFS endpoint required

- **Authentication Support**:
  - Client certificate DN (Distinguished Name) forwarding
  - Custom header support for authentication passthrough
  - Integration with secure WFS endpoints

- **Request Optimization**:
  - Automatic selection between GET and POST requests
  - POST preference for complex filters
  - Configurable timeout and retry behavior
  - Connection pooling for performance

**MCP Tools Exposed:**

Tools are registered dynamically at startup, and which ones you get depends on
`ROOTS_OGC_TOOL_MODE`:

| Mode | Tools registered |
|---|---|
| `per-layer` (default) | One query tool per discovered layer, plus **GetLayerInfo** (layer schema and metadata via DescribeFeatureType) |
| `search` | **GetFeatures** (execute WFS GetFeature requests) and **ListLayers** (browse available layers), plus GetLayerInfo |

## Configuration

The server is configured via environment variables with the `ROOTS_OGC_` prefix.

### Required Environment Variables

| Variable | Description |
|----------|-------------|
| `ROOTS_OGC_WFS_URL` | WFS endpoint URL |
| `ROOTS_OGC_WARDEN_URL` | Warden service URL for authentication |
| `ROOTS_OGC_S3_BUCKET` | S3 bucket for data storage |

### Optional Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ROOTS_OGC_SERVER_NAME` | `ogc-mcp-server` | Must equal the gateway registry id (the Helm server entry's `name`). Long tool names are cut to fit that id, so a mismatch can drop them. |
| `ROOTS_OGC_HOST` | `127.0.0.1` | Server host |
| `ROOTS_OGC_PORT` | `8000` | Server port |
| `ROOTS_OGC_TRANSPORT` | `stdio` | Transport protocol |
| `ROOTS_OGC_WFS_VERSION` | auto | WFS version (auto-negotiated) |
| `ROOTS_OGC_WFS_TIMEOUT` | `90` | Request timeout in seconds |
| `ROOTS_OGC_WFS_BYPASS_CDN_CACHE` | `false` | Add a unique `_nocache` parameter to GetFeature GETs so they skip a CDN cache. On for NOAA, whose CDN holds pages ~2 min while the layer reloads every 1–2 min |
| `ROOTS_OGC_DISCOVERY_MAX_ATTEMPTS` | `3` | Max startup discovery attempts before failing to launch (discovery is launch-critical) |
| `ROOTS_OGC_DISCOVERY_RETRY_BASE_DELAY` | `2.0` | Base seconds for exponential backoff between discovery attempts |
| `ROOTS_OGC_WFS_SUPPORTS_CQL` | `true` | Allow CQL filters. An upper bound, not a switch: `false` forces the XML filter, `true` lets the per-endpoint probe fall back to XML where `cql_filter` is accepted but ignored. Set `false` explicitly for a **WFS 1.0.0** endpoint that ignores `cql_filter` — 1.0.0 cannot be probed, so nothing else will catch it. |
| `ROOTS_OGC_WFS_SPATIAL_PREDICATE` | `BBOX` | Predicate for a location filter on the **XML filter path only** — an endpoint that applies `cql_filter` always gets the exact `INTERSECTS`, since CQL's own `BBOX` takes loose corners rather than a geometry. `BBOX` is index-answered and fast but matches the query geometry's extent, so results are a superset of the geometry. Set `INTERSECTS` for an exact test. |
| `ROOTS_OGC_WFS_SRS_NAME` | `EPSG:4326` | Spatial reference system |
| `ROOTS_OGC_S3_PREFIX` | `xylem` | S3 prefix for output |
| `ROOTS_OGC_TOOL_MODE` | `per-layer` | Tool registration mode |

### Example Configuration

```bash
export ROOTS_OGC_SERVER_NAME=roots-geospatial-ogc-usgs
# NOTE: the USGS govunits WFS started returning HTTP 400 as of 2026-06-26
# (a per-MapServer breakage — other services on the same USGS host are fine).
# Using the transportation service in the meantime. Restore govunits when it
# recovers. See docs/investigations/2026-06-26-usgs-wfs-outage.md
export ROOTS_OGC_WFS_URL=https://carto-wfs.nationalmap.gov/arcgis/services/transportation/MapServer/WFSServer
export ROOTS_OGC_WARDEN_URL=http://localhost:8010
export ROOTS_OGC_S3_BUCKET=fangorn-local-data
```

## Testing with MCP Inspector

The MCP Inspector is a tool for testing MCP servers interactively. To test the OGC MCP server:

1. Navigate to the `packages/roots/geospatial/fangorn/roots/geospatial/ogc` directory:
   ```bash
   cd packages/roots/geospatial/fangorn/roots/geospatial/ogc
   ```

2. Run the inspector with the provided configuration:
   ```bash
   npx @modelcontextprotocol/inspector --config mcp.json
   ```

3. The inspector will start and connect to the configured WFS server. You can then:
   - View available tools (one per layer)
   - Test tool calls with different parameters
   - Inspect responses and debug issues

The `mcp.json` file configures the inspector to connect to the USGS National Map
`transportation` WFS by default. This is a temporary substitute for the USGS
`govunits` endpoint, which started returning HTTP 400 as of 2026-06-26 — a
per-MapServer breakage on the USGS side, not a host outage (see
`docs/investigations/2026-06-26-usgs-wfs-outage.md`). Restore `govunits` when it
recovers.

## Running Tests

The project includes both unit tests and integration tests.

### Run All Tests

```bash
uv run pytest -v
```

### Run Only Integration Tests

Integration tests connect to real WFS endpoints and are marked with the `integration` marker:

```bash
uv run pytest -v -m "integration"
```

### Run Only Unit Tests

To exclude integration tests:

```bash
uv run pytest -v -m "not integration"
```

### Test Coverage

The test suite includes:
- **Unit Tests**:
  - Filter processing (CQL and XML)
  - XML builder functionality
  - Request builder
  - Layer plugin system
  - Ellipse geometry conversion
  - Mock client behavior

- **Integration Tests**:
  - Real WFS endpoint queries
  - End-to-end GetFeature operations
  - Layer discovery and schema retrieval

## Installation

Install the package using uv:

```bash
uv sync --all-packages --all-groups
```

Or install with test dependencies:

```bash
uv sync --all-packages --all-groups
```

## Usage

### As a Standalone Server

Run the server with environment variables:

```bash
# USGS govunits WFS is down (HTTP 400 as of 2026-06-26, per-MapServer breakage);
# using the transportation service on the same USGS host in the meantime.
# See docs/investigations/2026-06-26-usgs-wfs-outage.md
ROOTS_OGC_WFS_URL=https://carto-wfs.nationalmap.gov/arcgis/services/transportation/MapServer/WFSServer \
ROOTS_OGC_WARDEN_URL=http://localhost:8010 \
ROOTS_OGC_S3_BUCKET=fangorn-local-data \
uv run roots-geospatial-ogc
```

### As an MCP Server

The server implements the Model Context Protocol and can be used with any MCP-compatible client. Configure your MCP client to run:

```bash
uv run roots-geospatial-ogc
```

With the `CONFIG_FILE` environment variable pointing to your configuration.

## Development

### Project Structure

```
fangorn/roots/geospatial/ogc/
├── app.py              # FangornMCP app + dynamic per-layer tool registration
├── server.py           # Entry point (`roots-geospatial-ogc`)
├── clients/            # Async HTTP + WFS clients (no WMS client — WFS only so far)
├── filters/            # CQL and XML filter encoders, shared by clients/ and services/
├── models/             # Config and response models
└── services/           # Capabilities parsing, layer handling, query execution
```

Geometry helpers are not here — they live in `fangorn.roots.core.geometry`, shared with
every other roots server.

### Adding New Features

1. **New tools**: add a module under `services/` and register it from `app.py`
2. **Custom filters**: add to `filters/` (`base.py`, `cql.py`, `xml.py`)

## Dependencies

- **heartwood[mcp]**: the `FangornMCP` server framework
- **owslib**: OGC web services library
- **shapely**: Geometry operations
- **httpx**: Async HTTP client
- **lxml**: XML processing
- **geojson-pydantic**: GeoJSON validation
- **gdal**: Geospatial data abstraction library

## License

See the main project LICENSE file.

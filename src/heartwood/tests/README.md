# Heartwood tests

Unit tests for the `heartwood` package — the shared foundation every service
imports. No cluster required.

```bash
uv run pytest src/heartwood/tests/                 # all
uv run pytest src/heartwood/tests/mcp/ -v          # one area
uv run pytest src/heartwood/tests/ -k duckdb       # by keyword
```

## Layout

Test directories mirror the package they cover:

| Directory | Covers |
|---|---|
| `config/` | `BaseLoadableSettings`, CORS, timeout tiers |
| `datastore/`, `db/` | Storage abstractions, IAM auth, pooling |
| `duckdb/` | The shared `AsyncDuckDBPool` and its extensions |
| `enums/`, `exceptions/` | Shared enums and the error-code taxonomy |
| `iceberg/` | Catalog reader, read-expression dispatch, S3 retry |
| `logging/`, `observability/` | Loguru setup, OTEL tracing, log/trace correlation |
| `mcp/` | MCP server framework, auth middleware, `RequestContext` |
| `models/` | Domain models — workspace objects, dimensions, gateway, provenance |
| `streaming/` | The streaming event taxonomy and its registry |
| `utils/` | Shared helpers (naming, context, constants) |

## Conventions

Per the repo standard, fixtures live at the top of the file that uses them and tests
must not share mutable state. The one `conftest.py` here is `observability/`: OTEL
lets a tracer provider be set only once per process, so those fixtures have to
attach a span exporter to whichever provider is already active. Use
`@pytest.mark.asyncio` for async tests and `@pytest.mark.parametrize` rather than
loops.

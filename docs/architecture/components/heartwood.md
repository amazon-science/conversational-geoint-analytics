# Heartwood — Shared Foundation

## Why Heartwood exists

Five services need to agree on what a "workspace object" is, what "dimensions" mean, what events look like on the wire, and how MCP tools are authenticated. Without a shared library:

1. **Model drift** — Entmoot's idea of a `WorkspaceObject` diverges from Xylem's. Serialization breaks silently. Field renames in one service break another.
2. **Duplicated infrastructure** — every service implements its own DuckDB pool, its own config loading, its own tracing setup, its own MCP server boilerplate. Bugs get fixed in one copy and not others.
3. **No coordination axis** — the dimensional model (tabular, spatial, temporal, imagery, model, capability) is what lets objects from different tools correlate without per-pair integration code. It must be defined once and shared.
4. **Wire protocol fragmentation** — streaming events flow from Entmoot through Valkey to the UI. If the event schema isn't shared, producers and consumers drift.

Heartwood is not deployed — it's a Python library that all services import. It provides the domain contract: models, events, MCP framework, DuckDB, config, observability.

## Features

### Domain models

| Model family | What it provides |
|--------------|------------------|
| **WorkspaceObject** | The universal container — typed, dimensional, workspace-scoped. Every dataset, document, model, and capability is a WorkspaceObject. |
| **Dimensions** | Six correlation axes that objects carry. Enables cross-dataset reasoning without integration code. |
| **Tool definitions** | Schema for tool name, description, input/output JSON schema. Shared between Xylem registry and Entmoot agents. |
| **Messages** | Chat message model with role, content, tool calls. Shared between Entmoot and UI. |
| **Provenance** | Source tracking: which tool/pipeline produced an object, when, with what parameters. |

### The workspace object and dimensional model

The **WorkspaceObject** is Fangorn's central domain primitive — every dataset, document, model, and capability is one. Heartwood defines the canonical model, the two-tier metadata system (dimensions + annotations), the Ref projection for agents, and the provenance contract.

This is a large enough topic that it has its own page: **[Workspace Object](workspace-object.md)** — covers the full model, all six dimensions, the Hint/Dense/Mutable annotation framework, the open annotation system, provenance, and the WorkspaceRef consumer projection.

### Streaming events

The wire protocol between Entmoot workers and UI clients (20 event types):

| Category | Events |
|----------|--------|
| **Lifecycle** | `ResponseStartEvent`, `ResponseEndEvent`, `UserMessageEvent` |
| **Content** | `ContentEvent`, `ReasoningEvent`, `ArtifactEvent` |
| **Tool execution** | `ToolCallEvent`, `ToolReturnEvent`, `MetadataEvent` |
| **Documents** | `DocumentEvent`, `CitationEvent` |
| **Scheduling** | `ScheduledExecutionStartedEvent`, `ScheduledExecutionProgressEvent`, `ScheduledExecutionCompletedEvent` |
| **Spawned workers** | `WorkerStartEvent`, `WorkerEndEvent` |
| **UI control** | `UIActionEvent`, `NoteEvent` |
| **Errors** | `ErrorEvent`, `StatusEvent` |

Each event carries: `execution_id`, `sequence` (ordering), `emit` (send to SSE?), `persist` (write to Postgres?), `message_part` (accumulate into chat message?), `timestamp`.

### MCP framework

Shared infrastructure for building MCP servers (used by all roots servers and Xylem):

| Component | What it provides |
|-----------|------------------|
| **FangornMCP** | FastMCP wrapper with config, tool registration, middleware stack |
| **Auth middleware** | HTTP-layer JWT validation via Warden; injects `RequestContext` into tool handlers |
| **Tool decorator** | `@mcp_tool` with workspace context injection, error handling, progress reporting |
| **Content labels** | Standard content-type tagging for tool responses |
| **Worker context** | Distributed task primitives: progress reporting, error raising, cancellation |

### DuckDB pool

Shared connection pool for analytical queries:

| Feature | Description |
|---------|-------------|
| **Extension management** | Auto-loads: spatial, httpfs, aws, h3, iceberg |
| **Iceberg scanning** | `iceberg_scan()` with version guessing for PyIceberg-written tables |
| **Connection pooling** | Configurable pool size with async acquire/release |
| **CTE generation** | Build multi-table queries from workspace object locations |

### Configuration

| Feature | Description |
|---------|-------------|
| **BaseLoadableSettings** | Pydantic settings with env var → `.env` → constructor → default priority |
| **Naming convention** | `<COMPONENT>_<SUBCOMPONENT>_<SETTING>` prefix pattern |
| **SecretStr** | Sensitive values never logged; `hide_input_in_errors=True` |

### Observability

| Feature | Description |
|---------|-------------|
| **OpenTelemetry tracing** | `configure_tracing()` + `instrument_http_clients()` — call once at startup |
| **Span attributes** | Standard: `fangorn.execution_id`, `fangorn.workspace_id`, `mcp.server`, `mcp.tool` |
| **Structured logging** | Loguru with `trace_id`/`span_id` correlation |
| **MCP call spans** | `trace_mcp_call("server", "tool", workspace_id=ws_id)` |


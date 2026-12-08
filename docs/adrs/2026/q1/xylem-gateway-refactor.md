# Xylem gateway refactor

> **Status:** Draft
> **Component:** Xylem
> **Last updated:** February 2026

## Overview

Xylem currently serves two distinct gateway functions that are coupled in ways that create complexity:

1. **Data Gateway** - Workspace dataset management (CRUD, metadata, queries)
2. **MCP Gateway** - External MCP server registry and tool passthrough

The current architecture mounts a single MCP server at `/mcp` that combines:
- Built-in workspace tools (ListWorkspaceDatasets, GetDatasetSchema, SearchTools, ListRegisteredServers)
- Passthrough tools from all registered external MCP servers (19k+ tools)

This creates problems:
- Introspection is disabled because it would pull 19k+ passthrough tools
- Built-in tools aren't discoverable via the gateway's `search_tools()` API
- Workarounds like manual tool registration in `resources.py` add complexity

## Proposed architecture

Separate the MCP endpoints by concern:

```
Xylem Service
├── /api/v1/datasets/*        → REST: Workspace dataset operations
├── /api/v1/datasets/mcp      → MCP: "xylem-workspace" (built-in tools only)
│   ├── ListWorkspaceDatasets
│   ├── GetDatasetSchema
│   ├── SearchTools
│   └── ListRegisteredServers
│
├── /api/v1/gateway/*         → REST: MCP Gateway operations (registry, search)
├── /api/v1/gateway/mcp       → MCP: Passthrough to external servers
│   └── (tools from ESRI, OGC, analytics workers, etc.)
├── /api/v1/gateway/invoke    → REST: Internal tool invocation (Entmoot)
```

## Benefits

1. **Clean introspection** - `xylem-workspace` at `/api/v1/datasets/mcp` can be introspected normally (small tool set)
2. **Proper registration** - Register `xylem-workspace` pointing to datasets/mcp with `introspect=true`
3. **No manual registration** - Remove `_register_builtin_tools` hack from resources.py
4. **Clear separation** - Data tools vs gateway passthrough are distinct concerns
5. **Simpler testing** - Each MCP server has focused responsibility

## Implementation notes

- Create a new smaller `FangornMCP` instance for datasets/mcp with only built-in tools
- Move passthrough manager to gateway/mcp endpoint
- Update `register-servers.sh` to point `xylem-workspace` to `/api/v1/datasets/mcp`
- Discovery tools (SearchTools, ListRegisteredServers) stay in datasets/mcp since they help agents discover capabilities

## Current workaround

Until this refactor, `register-servers.sh` registers `xylem-workspace` with `introspect=false` and the built-in tools are manually defined in the registration. This works but duplicates tool definitions.

## Related documentation

- Container diagram
- API protocol strategy

# Component Diagrams (C4 Level 3)

Component diagrams zoom into each container, showing the internal building blocks, the *why* behind each service, and the complete feature inventory.

| Container | Purpose | Document |
|-----------|---------|----------|
| **Entmoot** | Agent orchestration — execution, streaming, ML workflows | [Entmoot](entmoot.md) |
| **Xylem** | Data gateway — tool routing, object catalogue, query engine | [Xylem](xylem.md) |
| **Warden** | Authorization — identity, workspaces, delegation, audit | [Warden](warden.md) |
| **Roots** | Domain tools — external data, compute, ML, platform utilities | [Roots](roots.md) |
| **Heartwood** | Shared foundation — domain models, dimensions, events, MCP framework | [Heartwood](heartwood.md) |
| ↳ Workspace Object | The universal data primitive: types, dimensions, annotations, provenance | [Workspace Object](workspace-object.md) |
| **Web UI** | Intelligence workbench — chat, multi-viewport, plugins, SDK | [UI](ui.md) |

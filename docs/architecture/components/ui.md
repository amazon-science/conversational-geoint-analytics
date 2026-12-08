# Web UI — Intelligence Workbench

## Why the UI exists

Analysts don't interact with REST APIs. They need a visual environment where they can:

1. **Converse with agents** and watch them work in real-time — see tool calls fire, results arrive, artifacts generate
2. **View data spatially and temporally** — not as JSON blobs, but as maps, timelines, tables, and graphs
3. **Compose views** — see a map and a data table and a chat simultaneously, with selection syncing between them
4. **Extend without rebuilding** — new visualization types ship as plugins that register at runtime, not application releases

The UI is the primary interface for non-technical users. Everything else (API, MCP, CLI) serves developers and agents.

## Features

### Conversational analysis

| Feature | Description |
|---------|-------------|
| **Streaming chat** | Real-time SSE display of agent tool calls, reasoning, and responses |
| **Multi-session management** | Create, switch, archive chat sessions per workspace |
| **Artifact viewer** | Inline rendering of agent-generated markdown, HTML, SVG, code, and of uploaded PDF/PNG/JPEG documents, which are rendered from the original file (page navigation, zoom) rather than from text |
| **Citation tracking** | Click-through references to source documents with page/section |
| **Tool call visualization** | Expandable display of each tool invocation with arguments and results |

### Multi-viewport workspace

| Feature | Description |
|---------|-------------|
| **Split-pane composition** | Open multiple views simultaneously in resizable panels |
| **Built-in viewports** | chat, map, explorer, properties, artifacts, timeline, data-sources, documents (the Document Upload pane — upload PDF/image documents to the workspace through Xylem's presigned upload), plan (the scripts viewport — the id was never renamed), alerts, members, workspace-skills (the workspace Skills pane — the skills this workspace's agent is offered; owners save their own), iframe, mlflow, capabilities, lineage; plus grafana, mcp-registry, llm-control, skills, context-blocks and system-prompt ([Skills and Context](../../concepts/skills-and-context.md)), which are platform-scoped and so appear only in the `/admin` pane |
| **Selection sync** | Select objects in one viewport, highlight in others |
| **Dimensional filtering** | Viewports declare data requirements (spatial, temporal, queryable); objects auto-filter |
| **Focus mode** | Maximize a single viewport for deep analysis |

### Data management

| Feature | Description |
|---------|-------------|
| **Workspace browser** | Create, switch, share workspaces from home page |
| **Dataset catalogue** | Browse workspace objects with dimensional metadata |
| **File download** | Direct-from-S3 download via presigned URLs — how a BLOB (imagery, archives, TIFF) is taken out, since it has no rows to export. PDF, PNG and JPEG also preview inline in the artifact viewer; other BLOB types have no preview |
| **Layer control** | Per-map Layers panel: show/hide, color, opacity, size, style, color-by-column (with legend), label column, reorder, "only this", remove all. The agent drives the same settings through `ui.style` / `ui.hide` / `ui.hide_others` / `ui.remove` / `ui.clear_layers`; they persist in the workspace layout (`MapLayerV1`) |
| **Annotations** | Tag and annotate workspace objects |

### Monitoring and alerting

| Feature | Description |
|---------|-------------|
| **Notification bell** | Unread alert count with dropdown panel |
| **Real-time alerts** | Monitor state declared by a script surfaces in the alerts viewport and the notification bell (derived from the alert feed, not a dedicated event) |
| **Monitor surface** | View monitors and their declared state; dismiss notifications. Monitors are declared by scripts, so there are no rules to create here |

### Agent configuration

| Feature | Description |
|---------|-------------|
| **Agent editor** | Create/edit agent definitions: model, system prompt, tool groups |
| **Script viewer** | Inspect saved code and its AST-derived flow; edit parameters, trigger runs, and manage schedules |
| **Capabilities viewport** | Browse deployed model capabilities, inspect one's schema and eval metrics, and invoke it from a playground form. Builds happen in chat, so there is no build surface here |

## Plugin system

The UI is plugin-extensible. Built-in viewports are themselves plugins — the SDK is capability-complete for first-party use.

### Contribution types

| Type | What plugins register |
|------|----------------------|
| **ViewportContribution** | New visualization pane types with lazy-loadable React components |
| **EventRendererContribution** | Custom renderers for streaming event types (override built-in rendering) |
| **PanelContribution** | Sidebar panels, viewport headers, toolbars |
| **MenuContribution** | Context menus, header menus with operator bindings |
| **KeymapContribution** | Keyboard shortcuts bound to operators |
| **Operator** | Scriptable business logic invoked by menus, keymaps, or UI actions |

### Plugin lifecycle

```typescript
export const manifest: PluginManifest = {
  id: "my-plugin",
  contributions: { viewports: [...], renderers: [...] }
}

export function activate(context) {
  // Dynamic registration, subscriptions
}

export function deactivate() {
  // Cleanup
}
```

## SDK packages

### `@fangorn/core` — Framework-agnostic client

Typed API client library usable without React:

| Export | Purpose |
|--------|---------|
| `FangornClient` | Main API entry point |
| `EntmootClient` | Agent execution, chat, sessions |
| `XylemClient` | Data catalogue, tool queries |
| `WardenClient` | Auth, workspace management |
| `GatewayClient` | Tool definitions, schema discovery |
| `streamSSEGet()` | Async generator for agent streaming events |
| `TokenProvider` | Pluggable auth (static, caching, custom) |

### `@fangorn/plugins` — Plugin SDK

Framework for extending the UI without modifying the application:

| Export | Purpose |
|--------|---------|
| `PluginManifest` | Declare what a plugin provides |
| `PluginRegistry` | Runtime registration of plugins |
| `OperatorRegistry` | Lifecycle management (load, activate, deactivate) |
| Contribution types | ViewportContribution, EventRendererContribution, PanelContribution, etc. |

### `@fangorn/react` — Embedding provider

React context provider for embedding Fangorn in other applications:

```tsx
<FangornProvider config={{ baseUrl, auth, defaultWorkspace }}>
  <YourApp />  {/* useFangorn() */}
</FangornProvider>
```

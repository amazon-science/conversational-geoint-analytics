# Web UI

The UI is a multi-package TypeScript workspace in `packages/ui/`. It provides the chat interface, workspace management, artifact viewer, and a plugin system for custom viewports.

## Package structure

```
packages/ui/
├── app/                  # Next.js application (deployed)
│   ├── app/             # Next.js app router pages
│   ├── components/      # React components
│   ├── hooks/           # Custom React hooks
│   ├── lib/             # State management, API clients, utilities
│   ├── __tests__/       # Jest unit tests
│   ├── tests/           # Playwright E2E tests
│   └── scripts/         # Build and codegen scripts
├── core/                 # SDK — typed API client + streaming
│   ├── src/
│   │   ├── client/      # Generated API client (OpenAPI)
│   │   ├── streaming/   # SSE event consumer
│   │   ├── auth/        # Token management
│   │   └── types/       # Shared type definitions
│   ├── openapi/         # Generated OpenAPI specs (gitignored; produced from the
│   │                    #  Pydantic models via `make codegen-types`)
│   └── scripts/         # Client generation scripts
├── plugins/              # Plugin SDK — viewport contribution system
│   └── src/
│       ├── contributions/ # ViewportContribution types
│       ├── registry.ts    # Plugin registry
│       ├── manifest.ts    # PluginManifest schema
│       ├── operator.ts    # Plugin lifecycle operator
│       └── hooks/         # Plugin React hooks
└── react/                # React provider — context + hooks for embedding
    └── src/
        ├── provider/      # FangornProvider context
        ├── hooks/         # useFangorn, plus the selection types
        └── context.ts     # React context definitions
```

## Architecture

```mermaid
flowchart TB
    subgraph Browser
        App[Next.js App]
        Plugins[Plugin Registry]
        Core[Core SDK]
    end

    subgraph Platform
        Entmoot[Entmoot API]
        Xylem[Xylem API]
        Warden[Warden API]
    end

    App --> Core
    App --> Plugins
    Core -->|REST + SSE| Entmoot
    Core -->|REST| Xylem
    Core -->|REST| Warden
    Plugins -->|ViewportContribution| App
```

## `app/` — The application

The deployed Next.js application. Key areas:

| Area | Purpose |
|------|---------|
| Chat interface | Message input, streaming response display, tool call visualization |
| Workspace management | Create, switch, share workspaces |
| Artifact viewer | Renders markdown, HTML, SVG, maps, tables from agent outputs |
| Notification system | Real-time alerts derived from script-declared monitor state |
| Agent configuration | Create/edit agent definitions, select models, configure tools |
| Scripts viewer | Inspect and run saved scripts (the viewport type is still `plan` in code) |
| Document upload | Upload, list and delete workspace documents (the `documents` "Document Upload" viewport) |

### State management

Zustand store with slices:

| Slice | Manages |
|-------|---------|
| `message-slice` | Chat messages, streaming events, notifications |
| `workspace-slice` | Active workspace, workspace list |
| `chat-ui-slice` | Chat surface state |
| `plan-slice` | Scripts viewport state (still named `plan` in code) |

### SSE event pipeline

```
Entmoot SSE stream
  → StreamingEvent objects
  → handleStreamingEvent() dispatches by type
  → on<EventType>Event handlers
  → routeToAppContext() for notifications
```

Event handlers are auto-discovered by naming convention: export `on<EventType>Event` from `message-handlers.ts`.

One `ui_action` asks for a reply: `capture_map_snapshot`, emitted by the agent's
`ui.snapshot()`. It waits in the same ordered queue as the other UI actions, so the
browser captures the target map (basemap + deck.gl canvases, downscaled JPEG) only
after the earlier actions have drawn. It then posts the image, or the reason it has
none, to `POST /executions/{id}/map-snapshots/{request_id}`
(`lib/store/map-snapshot-reply.ts`, `lib/map/map-snapshot.ts`). The agent sees the
image in the same turn.

The browser declares what it can answer on every submission, in
`client_capabilities` (here `["map_snapshot", "map_state"]`; `ClientCapability`
in Entmoot). The
agent is offered `ui.snapshot()`, in its SDK reference, `help()` and prompt rules,
only when the submitting client declared `map_snapshot`. Other API clients and
scheduled scripts declare none, so the method is not listed for them and fails at
once if called anyway. `ui.state()` is gated the same way on `map_state`. The eval
harness declares each one only for the scenarios whose browser it stands in for. A
future "ask the browser" feature adds a
`ClientCapability` member and maps it to the SDK methods it unlocks
(`CAPABILITY_GATED_METHODS` in `sandbox/sdk_registry.py`).

### Document surface

The Document Upload viewport (`components/viewports/documents-viewport.tsx`,
hooks in `hooks/use-documents.ts`) stores documents as ordinary workspace
objects through Xylem's presigned upload flow — there is no BFF route and the
UI pod is never in the byte path:

1. `POST /xylem/api/v1/upload/presign` opens a PENDING `blob` object (`source`
   fixed to `user-upload` by Xylem) and returns a presigned PUT;
2. the browser PUTs the file straight to S3 with the declared `Content-Type`;
3. `POST /xylem/api/v1/upload/complete` closes the object once Xylem has HEADed
   the bytes.

`XylemClient.uploadObject` in `@fangorn/core` runs all three steps and deletes
the PENDING object (best-effort) if the PUT fails. The listing is a server-side
filtered search (`source=user-upload`, `structure=blob`) of the active
workspace — the only workspace search reads. Delete goes through `DELETE /datasets/{id}`, which removes the bytes
and the catalogue row together.

- **Accepted types**: PDF, JPEG, PNG and TIFF — the text-analysis roots
  server's `SUPPORTED_MIME_TYPES` — so every upload is usable as a `document`
  argument to its Textract tools. Extraction itself is agent-driven through
  those tools; this pane does not start it. TIFF is accepted and extractable
  but cannot be viewed: browsers do not render it, so the artifacts viewport
  refuses it and the file is only available as a download from the explorer's
  Export tab (see [Viewing documents](#viewing-documents)).
- **Size**: a 50MB per-file cap, enforced client-side only — a presigned PUT
  binds bucket, key and content type but not length (see `src/xylem/AGENTS.md`).
- **CORS**: the browser PUTs, and later GETs, cross-origin to the content
  bucket, so the bucket needs a CORS rule allowing `GET` and `PUT` from the UI
  origin (`PUT` for the upload; `GET` because pdf.js fetches the PDF bytes
  cross-origin when a document is viewed). The CDK storage stack
  sets one for deployed environments (`dataBucketCorsOrigins` in
  `storage-stack.ts`): `https://<domainName>` for environments served at their
  domain, and any origin for review environments, whose UI is reached at the
  gateway load balancer's hostname — assigned only after CDK runs — while their
  `domainName` is a placeholder. Neither admits `localhost`, so a
  local dev bucket needs the rule added by hand for `http://localhost:3000` —
  the command is in the
  [local development setup](../../deployment/local-development.md#2-create-an-s3-bucket).
  Without it the PUT is refused by the browser, not by S3: nothing reaches S3 or
  Xylem's logs, and the pane reports only that the upload failed. A missing
  `GET` rule fails the same way when a PDF is opened, and the viewer reports
  only "Failed to load document".

#### Viewing documents

An uploaded PDF, PNG or JPEG opens in the **artifacts** viewport (explorer →
**Open Artifact**) and is rendered from the original file, not from extracted
text. The bytes never pass through Xylem or the UI pod:

1. `GET /xylem/api/v1/datasets/{id}/download` returns a short-lived presigned
   GET (`XYLEM_DOWNLOAD_URL_TTL_SECONDS`, 900s by default), minted when the
   document is opened;
2. a PNG or JPEG loads through an `<img>`; a PDF is opened by
   [pdf.js](https://mozilla.github.io/pdf.js/) (`pdfjs-dist`) and one page is
   painted at a time on a canvas, with page navigation and zoom.

- **From the agent**: `ui.open_document(document, blocks=, block_ids=, page=)`
  opens the same view, so the agent shows the real file instead of drawing a
  page of its own. It applies to PDF, PNG and JPEG only; Xylem refuses a TIFF or
  any other type, a document that isn't an uploaded file, and a `blocks` table
  that lacks `block_id`, `page` and the `bbox_*` columns or is the extraction of
  a different document, and the SDK raises so a rejection is never reported as
  success. The agent passes handles and `block_id` values from a query it ran,
  never coordinates: the browser looks each id up in the table's rows and draws
  those blocks, ignoring ids it doesn't find. Row/box selection sync is left
  off, since the explorer may not be showing that table. Each call carries a
  fresh request id, like the explorer's.
- **Outlining extracted text**: a row of an extracted-text table in the
  explorer (the `AnalyzeDocument` output, or a query over it) has its own
  **Open Artifact**, which opens the original on that row's page with its
  bounding box outlined. Boxes are page-relative (0-1) ratios, so they stay
  correct at any zoom, and are coloured by block type (table, form field,
  heading, line, other text). For a table that carries its own geometry (the
  extraction itself, or a query that kept the `page` and `bbox_*` columns),
  selecting a row selects its box and clicking a box selects its row. A table
  derived from an extraction by `block_id` is not kept in sync: its rows are a
  different dataset from the one the boxes come from, so clicking a box only
  emphasises it and leaves the explorer's selection alone. Citations draw the
  same way: every citation of the focused answer on the document is outlined and
  numbered.
  - **Which tables qualify** is decided from provenance, not column names. It
    follows the same signal `ResolveCitations` uses, a dataset the
    text-extraction tool wrote (its recorded `transformation`), but is stricter
    on purpose. Xylem walks `parent_dataset_ids`, accepts several extractions,
    and takes each block's document from its `document_id`, since a citation may
    name blocks of many documents. The explorer walks the lineage graph's edges
    and takes the document as the BLOB that extraction's producing invocation
    read, because a viewer opens exactly one. A table that merely has `page` and
    `bbox_*` columns, or whose lineage merely contains a blob, does not
    qualify. An extraction with no blob input or several, and a lineage with
    several extractions (a join of two documents), offer no action unless the
    table's own `document_id` values name exactly one.
  - **Derived tables**: a query that keeps `block_id` but drops the geometry is
    placed by looking each `block_id` up in the extraction it came from. That
    lookup reads the extraction through the dataset `/data` route, which Xylem
    caps (`MAX_DATASET_ROWS`, 10,000), so blocks past the cap get no action.
  - **Reopening**: each open carries a fresh request id, so choosing the same
    row again returns the reader to it after they paged away, and returns the
    pane to the document after they went Back to the artifact list.
- **Bundled, not fetched**: pdf.js and its worker ship with the app (the worker
  URL is resolved by the bundler and served from the UI's own origin, under the
  CSP's existing `worker-src 'self' blob:`), never from a CDN, so air-gapped
  deployments render documents too.
  The library is loaded on first use, so pages that never open a PDF do not
  pay for it.
- **One fetch per PDF**: pdf.js is told not to range-request or stream
  (`disableRange`, `disableStream`), so the whole file is fetched once while
  the presigned URL is valid. Otherwise a reader paging forward after the URL
  expired would hit a 403 mid-document. A large PDF therefore downloads in full
  before its first page paints.
- **CSP**: PDFs load through `connect-src`, which already allows
  `https://*.amazonaws.com`. Images load through `img-src`, so the production
  CSP branches also allow `https://*.amazonaws.com` there (the dev server's
  CSP is permissive and would not show a gap). Both are scoped to that host
  pattern, not to any `https:` origin.
- **Failures**: a presigned URL that cannot be minted, or an image the browser
  cannot load (blocked by CSP, or expired), shows "Failed to load document"
  with a **Retry** that presigns again. A PDF that pdf.js cannot open shows
  "Could not open PDF" with pdf.js's reason, and a page that fails to paint
  shows a banner over it; neither has a Retry.
- **TIFF and other types**: the viewer renders only `application/pdf`,
  `image/png` and `image/jpeg`. TIFF is accepted by the upload pane (Textract
  reads it) but cannot be viewed. The artifacts viewport refuses any other BLOB
  type too, so those are only available as a download from the explorer.

## `core/` — SDK

Typed client library for platform APIs. Can be used independently of the app (for embedding, testing, or other UIs).

- **API client**: Generated from OpenAPI specs via codegen scripts
- **Streaming**: SSE event consumer with typed event dispatch
- **Auth**: Token acquisition, refresh, and injection

## `plugins/` — Viewport contribution system

Plugin SDK that allows new visualization types to be added without modifying the application:

| Concept | Purpose |
|---------|---------|
| `PluginManifest` | Declares what a plugin provides (viewports, actions, panels) |
| `ViewportContribution` | A component that renders a specific data type |
| `PluginRegistry` | Runtime registry of loaded plugins |
| `OperatorRegistry` | Lifecycle management (load, activate, deactivate) |

Plugins register at runtime through the registry. The app renders contributions based on workspace object types.

## `react/` — Embedding provider

React context provider for embedding Fangorn capabilities in other applications:

```tsx
<FangornProvider config={{ baseUrl, auth, defaultWorkspace }}>
  <YourApp />
</FangornProvider>
```

Exposes one hook, `useFangorn()`, plus the `SelectionState` / `EntityFocus` types.

## Testing

| Layer | Tool | Command |
|-------|------|---------|
| Unit tests | Jest (jsdom) | `cd packages/ui/app && npm run test` |
| E2E tests | Playwright | `cd packages/ui/app && npm run test:e2e` |
| Type checking | TypeScript | `npm run build` |
| Linting | ESLint v9 | `npm run lint` |

## Deployment

- Built as a Docker image (`fangorn-ui`) using the `docker/ui/` Dockerfile
- Runs Next.js dev server with Turbopack in the k8s pod (HMR via hostPath mount)
- Production builds use `next build` with static optimization
- Served at `/` through Envoy Gateway

### Banner

An optional, display-only banner across the top of every screen, and
optionally the bottom (`components/app-banner.tsx`). It is read from runtime
config (`lib/runtime-config.ts`), so one image serves every environment. Set
the variables in the chart's `ui.env`:

| Variable | Effect |
|----------|--------|
| `NEXT_PUBLIC_BANNER_TEXT` | Banner text, e.g. `STAGING`. Unset (the default) renders no banner. |
| `NEXT_PUBLIC_BANNER_COLOR` | Background, any CSS color. Unset renders neutral gray. Text is black or white, picked for contrast against hex colors. |
| `NEXT_PUBLIC_BANNER_FOOTER` | `true` also renders the banner at the bottom. |

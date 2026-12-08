# Roots — Domain Tool Servers

## Why Roots exists as a pattern

Every capability in Fangorn — querying ESRI features, training ML models, generating documents, evaluating alert conditions — is a tool. The question is: where do tools live?

1. **Isolation** — a misbehaving ESRI connector (rate-limited, crashing, slow) must not take down the analytics engine or the alert system. Separate processes, separate failure domains.
2. **Independent scaling** — spatial analytics is compute-heavy; a data connector is IO-heavy. They need different resource profiles and replica counts.
3. **Credential scoping** — an ESRI server holds ESRI credentials; a KServe server holds cluster credentials. No server holds credentials it doesn't need. Blast radius is bounded.
4. **Composability without coupling** — agents compose tools from any combination of servers without those servers knowing about each other. Adding a new server doesn't change existing ones.
5. **Mechanical extension** — the uniform contract (MCP server + standard tool registration) makes adding a new integration a matter of writing one server against a known shape.

The alternative — a monolithic tool service — would conflate failure domains, complicate credential management, and make the platform harder to extend.

## The contract

Every roots server follows the same interface:

| Contract element | What it guarantees |
|------------------|-------------------|
| **MCP protocol** | Standard tool discovery and invocation over HTTP+SSE |
| **Workspace scoping** | Every call carries workspace context; outputs are workspace-isolated |
| **Statelessness** | No local state between calls; persistence is S3 or Xylem. One exception: `roots-mlops-capabilities` owns its own Postgres schema |
| **Data production** | Tools write results to S3 and return metadata; Xylem catalogues the object |
| **Platform credentials** | Secrets resolved from environment at startup; never embedded in tool code |
| **Health endpoint** | Standard health check for Xylem's registry to monitor |

## Server inventory

### External data acquisition

These servers connect to external APIs and produce workspace objects from external data sources.

> Which of these actually deploy is per-environment. `roots-geospatial-location` is disabled
> today and `roots-connectors-opensearch` is example-only (no server instances configured).
> `packages/infrastructure/config/components.yaml` is the source of truth.

| Server | Why it exists | Tools |
|--------|--------------|-------|
| **roots-geospatial-esri** | ArcGIS is the dominant enterprise GIS platform; analysts need feature layer queries without learning ArcGIS REST API | One dynamically-registered query tool per configured feature service (discovered at startup); the layer is a parameter, not a separate tool |
| **roots-geospatial-ogc** | OGC WFS/WMS is the open standard for geospatial services; many government and academic sources only speak OGC | Dynamic per-layer tools (auto-discovered from WFS capabilities): GetFeature queries with spatial/attribute filters |
| **roots-geospatial-location** | Amazon Location provides production geocoding and routing without third-party API keys | `Geocode`, `ReverseGeocode`, `CalculateRoute`, `OptimizeWaypoints`, `SearchNearby`, `SearchPlaces` |
| **roots-connectors-opensearch** | Full-text search across indexed documents and structured data | `Search`, `LuceneQuery`, `DiscoverFields` |
| **roots-connectors-openapi** | Generic connector for any OpenAPI 3.x REST API — point it at a spec URL (one pod per spec) and it self-assembles its toolset, no per-API code. Returns the raw API response — unlike the other servers here it does **not** persist a `WorkspaceObject` | One dynamically-registered tool per spec operation (path × method), discovered at startup, plus a static `ListOperations` introspection tool |
| **roots-geospatial-stac** | STAC (SpatioTemporal Asset Catalog) is the standard for satellite imagery and remote sensing data | `DownloadAsset`, plus one tool per collection in the default `per-collection` mode. The `discovery` mode instead exposes `ListCollections`, `GetCollection`, `ListItems`, `GetItem` |
| **roots-text-documents** | Documents arrive as PDFs and scans, not tables; Amazon Textract extracts their text, tables, and form fields so the rest of the platform can query them as data | `AnalyzeDocument` (synchronous, the default route; multi-page PDF/TIFF is split and analysed one page per call, each page ≤10 MB, document ≤`max_source_document_bytes`, 25 MiB by default), `StartDocumentAnalysis` + `GetDocumentAnalysis` (asynchronous; only for a document over that cap, or when extracting hundreds of documents in one task). `AnalyzeDocument` and `GetDocumentAnalysis` persist one row per Textract block, with readable assembled text on layout paragraphs, tables, and form fields (both `AnalyzeDocument` and `StartDocumentAnalysis` request the LAYOUT feature by default, and every row carries the source document's document_id; `GetDocumentAnalysis` takes the document the job was started from); `StartDocumentAnalysis` returns only a job_id |

### Compute and analytics

These servers perform computation on data already in the workspace — no external API calls.

| Server | Why it exists | Tools |
|--------|--------------|-------|
| **roots-platform-analytics** | Agents need to run SQL, profile datasets, and compute statistics without writing custom code | `RunSQLQuery`, `PreviewDataset`, `ProfileDatasetColumn`, `SummarizeDataset`, `SaveDataset` |
| **roots-geospatial-geoprocessing** | Spatial operations (buffer, intersect, distance) are fundamental to geospatial workflows but complex to express in SQL | `Buffer`, `Centroid`, `Distance`, `Intersect`, `RenderSVG`, `Union` |
| **roots-geospatial-spatial-analytics** | Advanced spatial statistics go beyond simple geometry operations — density estimation, trajectory clustering, anomaly detection | 20 tools: `ScoreAnomaly`, `FindAnomalousEntities`, `ProfileEntity`, `SpaceTimeCorroboration`, `AnalyzeSignal`, `BuildKDE`, `FindHotspots`, `EvaluateDensity`, `DetectCycles`, `ProfileRegion`, `CompareDistributions`, `ScorePattern`, `SegmentTracks`, `TagVisits`, `ExtractCorridors`, `AnalyzeDwell`, `BuildODMatrix`, `BuildTransitionTable`, `PredictTrajectory`, `DetectRouteDeviations` |
| **roots-mlops-predictor** | KServe custom predictor runtime — loads user Python code as a model server for inference | (Not MCP — standalone inference runtime) |

### ML infrastructure

These servers manage the machine learning lifecycle — from training to deployment to serving.

| Server | Why it exists | Tools |
|--------|--------------|-------|
| **roots-mlops-training** | End-to-end ML lifecycle requires coordinating MLflow (tracking), Kubernetes Jobs (execution), and KServe (serving) | `Train`, `Deploy`, `DeployRegisteredModel`, `GetTrainingJobStatus`, `GetTrainingMetrics`, `CancelTrainingJob`, `GetExperiment`, `ListExperiments`, `GetRun`, `ListRuns`, `GetRegisteredModel`, `ListRegisteredModels`, `ScoreDataset` (batch-scores a workspace dataset with a registered model, in process). `Deploy(code_uri=, code_sha256=)` redeploys this capability's stored predictor code only if it still hashes to the recorded digest |
| **roots-mlops-kserve** | Read-only inspection of deployed model endpoints for agent decision-making | `GetEndpoint`, `ListEndpoints` |
| **roots-mlops-capabilities** | Trained model capabilities need a registry so agents can discover and invoke them | `RegisterCapability`, `ListCapabilities`, `ListCapabilityVersions`, `EvaluateCapabilityVersion`, `PublishCapabilityVersion`, `DeleteCapability`, `DeleteEndpoint`. A candidate that rolls a capability back records `rolled_back_from` and `rollback_reason`, written once |

### Platform utilities

These servers provide cross-cutting platform features — documents, script lifecycle.

| Server | Why it exists | Tools |
|--------|--------------|-------|
| **roots-platform-artifacts** | Agents author documents (HTML reports, SVG, markdown, code) and need them validated and stored as versioned DOCUMENT workspace objects, separate from datasets. The agent authors the content itself — the server validates and persists, it does NOT generate | `SaveArtifact`, `GetArtifact`, `ListArtifacts`, `UpdateArtifact`, `DeleteArtifact` |

> **Neither alerting nor scripts are servers.** There is no `roots-alerts` and no
> `roots-aspen`. A monitor is state a script declares about itself via the `alerts`
> SDK namespace (→ an in-process `SetAlertState` handler → `entmoot.alerts`), and
> the script lifecycle verbs are served in-process by Entmoot, which owns the rows.
> The user-facing feed is a derived view (`GET /api/v1/alerts/feed`), not a
> dispatched event. See
> [scripts-alerts-to-entmoot](../../adrs/2026/q3/scripts-alerts-to-entmoot.md) and
> the superseded [Aspen scheduling and alerts](../../adrs/2026/q2/aspen-scheduling-and-alerts.md).

## Dynamic vs. static tool discovery

| Pattern | Servers | How it works |
|---------|---------|--------------|
| **Dynamic** | esri, ogc, stac | Crawl external service directories at startup; create one tool per discovered layer. Tool catalogue grows as new layers are published upstream. |
| **Dynamic** | capabilities | Poll capability registry at startup; create one tool per registered model. Catalogue grows as agents build new capabilities. |
| **Dynamic** | openapi | Fetch an OpenAPI 3.x spec at startup; create one tool per operation (path × method). Catalogue is fixed to that spec version until the pod restarts (the spec is fetched once, no live re-introspection). |
| **Static** | analytics, geospatial, spatial-analytics, mlops, kserve, artifacts, location, opensearch, text-analysis, and capabilities' own lifecycle tools | Tools defined in `tools/`, auto-imported via `pkgutil`. Fixed catalogue that changes only with code deployments. (`capabilities` appears twice on purpose: its register/list/delete tools are static, the per-model surface above them is not.) |

## Adding a new server

A server lives in one domain package (`docs/adrs/2026/q4/roots-domain-packages.md`):

```
packages/roots/<domain>/
├── pyproject.toml     # [project.scripts] entry + the server's dependencies
├── tests/<type>/
└── fangorn/roots/<domain>/<type>/   # fangorn.roots.<domain>.<type>; no __init__.py
    ├── __init__.py                  #   in fangorn/, roots/ or <domain>/
    ├── config.py          # Subclass MCPServerSettings
    ├── server.py          # create_app() + main()
    └── tools/
        ├── __init__.py
        └── <tool>.py      # @mcp_tool decorated functions
```

1. Subclass `MCPServerSettings` for environment-driven configuration
2. Implement `create_app()` returning a FastAPI app with MCP routes
3. Decorate tool functions with `@app.tool(name=...)` — they receive workspace context
4. Add a values entry under `roots.<type>.servers[]` (the chart loops over it — you do not add a template) **and** a key in `packages/infrastructure/config/components.yaml`
5. Register it with Xylem: `make register-servers` locally, or `make register-servers-job` in-cluster (the reliable path when auth is an externally managed Keycloak)

That is the whole contract. The SDK classifies the tool catalogue into its `data.sources` / `capabilities` namespaces by each server's `tool_group` — a stored `ServerRegistration` attribute set on the server's registry entry in `configmaps.yaml` (`data-layers` for an external connector surfaced in `data.sources`, `capabilities` for the `roots-mlops-capabilities` server; in-platform compute servers omit it and are reached through the SDK's own verb namespaces). Miss the tag on a new connector *type* and it registers but never appears in `dir(data.sources)`. The registry enforces workspace isolation regardless.

The contract is small enough that autonomous agents can scaffold conforming servers from API documentation.

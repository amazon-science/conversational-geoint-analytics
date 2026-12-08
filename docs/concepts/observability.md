# Observability

How to trace a request across services, correlate logs with traces, and debug failures in a distributed system.

## The pipeline

```mermaid
flowchart LR
    Services[Python Services] -->|gRPC OTLP| Collector[OTEL Collector]
    Collector -->|gRPC OTLP| Tempo[Tempo]
    Tempo -->|HTTP query| Grafana[Grafana]
    Services -->|stdout| Logs[Container logs]
    Logs -->|tail| FluentBit[Fluent Bit]
    FluentBit -->|"OTLP/HTTP (local; CloudWatch Logs on AWS)"| Collector
    Logs -->|trace_id correlation| Grafana
```

| Component | Location | Purpose |
|-----------|----------|---------|
| **OTEL SDK** | Every Python service (via Heartwood) | Generates spans, propagates context |
| **OTEL Collector** | `fangorn-observability` namespace — OpenTelemetryCollector `otel`, run by the OpenTelemetry Operator as `otel-collector` | Receives spans, batches, exports to Tempo (X-Ray and CloudWatch on AWS) |
| **Tempo** | `fangorn-observability` namespace | Distributed trace storage |
| **Grafana** | `fangorn-observability` namespace — Grafana CR `grafana`, run by the Grafana Operator as `grafana-service`, port 3000 at `/grafana` | Trace visualization, dashboards |
| **Fluent Bit** | `fangorn-observability` namespace — FluentBit CR `fangorn-fluent-bit` and its Cluster* pipeline CRs, run by the Fluent Operator as a DaemonSet | Tails `fangorn-*` container logs, adds Kubernetes metadata, ships them: to CloudWatch Logs `/fangorn/<env>/platform` on AWS, over OTLP/HTTP to the OTEL Collector locally (printed by its `debug` exporter) |

## How tracing works

### Setup

Every service calls `configure_tracing()` at startup (in the FastAPI lifespan):

```python
from fangorn.heartwood.observability import (
    configure_tracing,
    instrument_fastapi,
    instrument_http_clients,
)

async with AsyncExitStack() as stack:
    stack.callback(shutdown_tracing)  # Flush on shutdown (registered first → runs last)
    configure_tracing()
    instrument_fastapi(app)
    instrument_http_clients()
```

Configuration is environment-driven:

| Variable | Purpose | Default |
|----------|---------|---------|
| `OTEL_SERVICE_NAME` | Service identifier in traces | Auto-derived from package name |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Collector endpoint | `http://otel-collector:4317` |
| `OTEL_SDK_DISABLED` | Kill switch | `false` |
| `OTEL_TRACES_SAMPLER_ARG` | Sample rate (0.0–1.0) | `1.0` (100%) |
| `FANGORN_ENV` | Sets `deployment.environment` attribute (on AWS the collector overwrites it with the Helm `aws.environment` value) | `development` |
| `FANGORN_RELEASE` | Sets `service.version`: the commit the platform was deployed from ([`global.release`](../deployment/configuration-reference.md#the-deployed-commit-globalrelease)) | unset (no `service.version`) |

### Span creation

Spans are created at three levels:

1. **Automatic** — FastAPI instrumentation creates `http.server` spans for every request
2. **Automatic** — HTTPX instrumentation creates `http.client` spans for outbound calls (and injects `traceparent`)
3. **Manual** — service code creates spans for significant operations:
   ```python
   with get_tracer().start_as_current_span("process_tool_result"):
       ...
   ```

### Context propagation

Trace context flows between services via W3C `traceparent` header:

| Hop | Mechanism |
|-----|-----------|
| Client → Envoy → Service | `traceparent` header (Envoy passes through) |
| Service → Service (HTTP) | HTTPX auto-injects `traceparent` |
| Entmoot API → Worker (Valkey) | `traceparent` stored in job payload, extracted by worker |
| Service → MCP Server | `traceparent` in HTTP headers (SSE transport) |

**Valkey bridge**: The API stores `traceparent` in the `AgentJob` payload. The worker extracts it and creates a linked span — this connects the user's request to the worker's execution even though they're in different processes.

## Custom span attributes

Fangorn adds domain-specific attributes to every span:

| Attribute | Value | Purpose |
|-----------|-------|---------|
| `fangorn.execution_id` | Warden-minted execution ID | Correlate all spans in one execution |
| `fangorn.workspace_id` | Primary workspace | Filter traces by workspace |
| `mcp.server` | Server name (e.g., "esri") | Identify MCP tool provider |
| `mcp.tool` | Tool name (e.g., "query_features") | Identify specific tool invocation |
| `rpc.system` | `"mcp"` | OTEL semantic convention |

These enable Grafana queries like:
- `{ fangorn.workspace_id = "ws-123" }` — all traces in a workspace
- `{ mcp.server = "esri" && status = error }` — failed ESRI calls
- `{ fangorn.execution_id = "exec-456" }` — everything one agent did

## Structured logging

Logs automatically include trace context for correlation:

### Development format

```
2024-06-15 10:30:45.123 | INFO | trace=abc12345 | entmoot::worker | worker.py:execute:142 | execution_id=exec-789 | Processing tool call
```

### Production format (JSON)

```json
{
  "timestamp": "2024-06-15T10:30:45.123Z",
  "level": "INFO",
  "name": "entmoot",
  "message": "Processing tool call",
  "trace_id": "abc123def456789...",
  "span_id": "def456abc123...",
  "source": {"file": "worker.py", "function": "execute", "line": 142},
  "extra": {"execution_id": "exec-789"}
}
```

The `trace_id` in logs matches the trace ID in Grafana/Tempo — click a log line, jump to the trace, see the full request path.

### Redaction

Both log formats and every exported span pass through
`fangorn.heartwood.observability.redaction`
(`src/heartwood/fangorn/heartwood/observability/redaction.py`) before they leave the process. It replaces JWTs, `Bearer` and `Basic` values,
AWS access key ids, and the value of any secret-named key (`password`,
`api_key`, `X-Amz-Signature`, any `*_token`) with `<redacted>`. In a JSON log
line, a secret-named `extra` field is blanked whole. On spans, string
attributes, exception events and the status description are scrubbed. A
`<redacted>` value in Grafana or CloudWatch means that redaction ran, not that
the value was empty.

### Configuration

| Variable | Effect |
|----------|--------|
| `HEARTWOOD_LOG_FORMAT=dev` | Colorized human-readable output |
| `HEARTWOOD_LOG_FORMAT=json` | Structured JSON (production default) |
| `LOG_LEVEL=DEBUG` | Minimum severity |
| `FANGORN_ENV=production` | Auto-selects JSON format |

## Error propagation

When an error crosses service boundaries, the response includes trace context:

```json
{
  "error_type": "ToolInvocationError",
  "message": "ESRI service returned 429",
  "trace_id": "abc123def456789...",
  "execution_id": "exec-789"
}
```

This means error notifications in the UI can link directly to the trace in Grafana — no manual correlation needed.

## Debugging a cross-service failure

### Starting from a user report

1. Get the `execution_id` from the UI (shown in execution details)
2. In Grafana → Explore → Tempo: `{ fangorn.execution_id = "exec-789" }`
3. See the full trace: API → Worker → Xylem → Roots → external API
4. Find the failing span (red), inspect attributes and error message
5. Click the `trace_id` to see correlated logs

### Starting from an error log

1. Find the error in pod logs: `kubectl logs -n fangorn-platform deployment/entmoot-worker`
2. Extract `trace_id` from the JSON log line
3. In Grafana → Explore → Tempo: search by trace ID
4. See what happened before and after the error across all services

### Starting from a slow response

1. In Grafana → Explore → Tempo: `{ fangorn.workspace_id = "ws-123" } | duration > 30s`
2. Find the slow trace — see which span took the most time
3. If it's a tool call: check `mcp.server` and `mcp.tool` attributes
4. If it's Bedrock: check model response time (often just LLM latency)

## Infrastructure

### OTEL Collector

The collector is one `opentelemetry.io/v1beta1` OpenTelemetryCollector named
`otel` in `helm/observability`. The OpenTelemetry Operator, which
`install-operators.sh` installs into `fangorn-infrastructure` in every
environment, turns it into the `otel-collector` Deployment and Service. The
operator names both after the CR, so `otel-collector.fangorn-observability.svc:4317`
— the `otelEndpoint` of every environment — depends on the CR keeping its name.
The CR sets `upgradeStrategy: none`, so an operator upgrade never rewrites its
config, and the operator rolls the pods whenever the config changes. The probes
come from the `health_check` extension.

- Receives: gRPC on `:4317`, HTTP on `:4318`
- Locally (track `local`): the core collector image; batches (1s timeout, 1024 spans) and exports gRPC to Tempo on `tempo:4317`; a `logs` pipeline takes Fluent Bit's container logs (OTLP/HTTP) to the `debug` exporter at `basic` verbosity, one line per batch in the collector's own log
- On AWS (track `aws`): the ADOT image under the `fangorn-observability` ServiceAccount (Pod Identity); traces go to X-Ray with `deployment.environment` set, metrics to CloudWatch EMF in the environment's own `Fangorn/<env>` namespace
- Rendering the chart needs the operator's API: `helm template` takes `--api-versions opentelemetry.io/v1beta1`

### Fluent Bit

Log shipping is one `fluentbit.fluent.io/v1alpha2` FluentBit CR plus the
cluster-scoped pipeline CRs it uses, in `helm/observability`
(`templates/fluent-bit.yaml`). The Fluent Operator, which `install-operators.sh`
installs into `fangorn-infrastructure` in every environment (with the chart's own
Fluent Bit pipeline off), renders the `ClusterFluentBitConfig` `fangorn-fluent-bit`
and the plugins it selects into a Secret and runs the CR as a DaemonSet that
reloads that Secret in place.

- Input: tail `/var/log/containers/fangorn-*.log` (pods whose name starts
  `fangorn-`, minus Fluent Bit's own), 5MB memory buffer, long lines skipped; no
  position DB and no PVC, so a restarted pod starts at the end of each file
- Parse and enrich: the CRI line format (containerd, as on EKS; a docker k3s
  writes json-file logs, which `helm-deploy-observability.sh` detects); the
  kubernetes filter adds pod, namespace, container and labels and merges a JSON
  log line into the record
- On AWS (track `aws`): CloudWatch Logs `/fangorn/<env>/platform`, one stream per
  pod (`<pod>-…`), under the `fangorn-fluent-bit` ServiceAccount, which has its
  own Pod Identity association to the observability role. The operator names the
  DaemonSet's ServiceAccount after the CR and owns it, so the CR must never be
  named after the shared `fangorn-observability` account
- Locally (track `local`): OTLP/HTTP to `otel-collector:4318`, the log line as the
  record's body and the metadata as attributes. See them with
  `kubectl logs -n fangorn-observability deploy/otel-collector` (batch counts); set
  the collector's `debug` exporter to `verbosity: detailed` to print each record
- Rendering the chart needs the operator's API: `helm template` takes
  `--api-versions fluentbit.fluent.io/v1alpha2`. `fluentBit.image.tag` defaults
  to a copy of `FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION`, which
  `sync-derived-versions.py` keeps in step, and the deploy also sets it from that pin

### Tempo

- Storage: a local PVC in every environment (`backend: local`) — no object store is configured
- Retention: no `compactor` stanza is set, so Tempo's upstream defaults apply
- Query: HTTP API on `:3200` (used by Grafana datasource)

### Grafana

Grafana is one `grafana.integreatly.org/v1beta1` Grafana CR named `grafana` in
`helm/observability`, plus one GrafanaDatasource CR per datasource. The Grafana
Operator, which `install-operators.sh` installs into `fangorn-infrastructure` in
every environment (watching only `fangorn-observability`), runs it as
`deployment/grafana-deployment` behind `svc/grafana-service` — the backend of the
gateway's `/grafana` route, so the CR keeps its name.

- Datasources: Tempo (default), CloudWatch + X-Ray (AWS environments), each a
  GrafanaDatasource the operator applies through Grafana's API. Grafana is
  stateless (no PVC): after a restart the operator re-applies them within
  `grafana.datasourceResyncPeriod` (1m).
- Plugins: no CR lists `spec.plugins`, so the operator downloads none. The X-Ray
  datasource's plugin is not in the image (it never was). Grafana keeps the
  image's bundled plugin versions (`plugins.preinstall_auto_update=false`): the
  operator's pod has a read-only root filesystem, where Grafana's start-up update
  of a bundled plugin would unload Tempo's.
- Admin login: generated by the operator into the Secret
  `grafana-admin-credentials` (`GF_SECURITY_ADMIN_USER` /
  `GF_SECURITY_ADMIN_PASSWORD`); there is no admin/admin default.
- Rendering the chart needs the operator's API: `helm template` takes
  `--api-versions grafana.integreatly.org/v1beta1` (and `opentelemetry.io/v1beta1`,
  `fluentbit.fluent.io/v1alpha2`)
- Access: `/grafana` via Envoy Gateway
- Auth: Warden ext-authz, but the **platform-admin variant** —
  `/api/v1/ext-authz/platform-admin`, not the plain path MLflow uses. Traces
  span every workspace, so Grafana requires the platform-admin role rather than
  any workspace membership. A 403 at `/grafana` means "authenticated, but not a
  platform admin" (`Platform administrator role required`), not an expired
  session; a 503 means Warden could not read your stored role, so retry. An
  admin with no workspace memberships still gets in — platform authority does
  not derive from membership.

### Enabling/disabling

Observability is optional — controlled via Helm values:

```yaml
observability:
  enabled: true
  otelEndpoint: "http://otel-collector:4317"
```

With no collector reachable the SDK degrades gracefully: `BatchSpanProcessor` logs the export failure and drops the spans. `OTEL_SDK_DISABLED=true` skips tracing setup outright.

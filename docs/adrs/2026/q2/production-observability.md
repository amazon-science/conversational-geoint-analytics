# Production observability and operational management

Design document for production-grade observability, automated health monitoring, and the data pipeline that bridges operational reliability with product intelligence and agentic evaluation.

| Field | Value |
|-------|-------|
| **Status** | Draft |
| **Component** | Infrastructure, Heartwood, Entmoot |
| **Branch** | TBD |

## Problem

Fangorn has solid observability foundations for local development — OTEL tracing, structured logging, health endpoints, canary tests — but lacks the durability, automation, and analytics required for production operations at scale (1,000+ concurrent requests per component).

Specific gaps:

1. **Logs vanish** — structured JSON logs go to stdout with no shipper. Pod restart = data loss. No way to search historical logs or correlate across services after the fact.
2. **Traces are ephemeral** — Tempo stores traces on local disk with 1-hour retention. Useless for post-incident investigation.
3. **No metrics** — no request rate, error rate, or latency tracking. No resource utilization dashboards. No way to detect degradation before users report it.
4. **No alerting** — no automated notification when services degrade, error rates spike, or pods crash. Canary tests are manual.
5. **No execution analytics** — execution history lives in PostgreSQL as raw rows. No aggregation of tool usage, success rates, cost, or quality trends over time.
6. **No feedback loop** — no mechanism to capture user satisfaction or feed production quality data back into the eval framework.

## Design principles

**Two deployment tracks** — AWS environments (dev, integ, prod) use managed services (CloudWatch, X-Ray). On-prem or air-gapped deployments use the full OSS stack (Loki, Prometheus, Tempo, Grafana, Alertmanager). Application code is identical — the abstraction boundaries are Fluent Bit output plugins and OTEL Collector exporters.

**Two collectors, clear responsibilities** — Fluent Bit (DaemonSet) handles log tailing, where it excels. ADOT/OTEL Collector (Deployment) handles traces and metrics over the network, where memory is predictable. At 1,000 concurrent requests per component, trace span volume makes a single combined collector a memory risk.

**Observability as data** — logs, traces, metrics, and execution records are not just for firefighting. They are the raw material for product analytics and agentic evaluation. Design the data model once, serve multiple consumers.

**Progressive deployment** — each phase is independently valuable. Don't gate alerting on having a full analytics pipeline.

## Architecture

Two deployment tracks sharing the same application instrumentation and two-collector pattern.

### AWS track (dev, integ, prod)

Zero persistent observability storage in-cluster. All durable storage is managed by AWS. Only stateless collectors run inside the cluster.

```mermaid
graph TB
    subgraph services ["Platform services"]
        xylem["🪵 Xylem"]
        entmoot["🌳 Entmoot"]
        warden["🛡️ Warden"]
        roots["🌱 Roots"]
    end

    subgraph collectors ["In-cluster collectors"]
        adot["ADOT Collector<br/><i>Deployment — traces + metrics</i>"]
        fluentbit["Fluent Bit<br/><i>DaemonSet — log tailing</i>"]
        canary["Canary CronJob<br/><i>Every 5 minutes</i>"]
    end

    subgraph aws ["AWS managed services"]
        xray["X-Ray<br/><i>Distributed traces</i>"]
        cwlogs["CloudWatch Logs<br/><i>Log aggregation + Insights</i>"]
        cwmetrics["CloudWatch Metrics<br/><i>Container Insights + custom</i>"]
        cwalarms["CloudWatch Alarms<br/><i>SNS → Slack / PagerDuty</i>"]
    end

    subgraph analytics ["Execution analytics"]
        etl["Analytics ETL<br/><i>Argo CronWorkflow</i>"]
        duckdb["DuckDB / Parquet<br/><i>Analytical queries on S3</i>"]
    end

    services -->|"OTLP gRPC"| adot
    services -->|"stdout JSON"| fluentbit
    adot -->|"traces"| xray
    adot -->|"metrics (EMF)"| cwmetrics
    fluentbit --> cwlogs
    canary -->|"put-metric-data"| cwmetrics
    cwmetrics --> cwalarms

    entmoot -->|"execution records"| etl
    xray -->|"trace spans"| etl
    etl --> duckdb

    style xylem fill:#BBF7D0,color:#000
    style entmoot fill:#DDD6FE,color:#000
    style warden fill:#BFDBFE,color:#000
    style roots fill:#FED7AA,color:#000
    style adot fill:#f5f5f5,color:#000
    style fluentbit fill:#f5f5f5,color:#000
    style canary fill:#f5f5f5,color:#000
    style xray fill:#FFEDD5,color:#000
    style cwlogs fill:#FFEDD5,color:#000
    style cwmetrics fill:#FFEDD5,color:#000
    style cwalarms fill:#FFEDD5,color:#000
    style etl fill:#f5f5f5,color:#000
    style duckdb fill:#f5f5f5,color:#000
```

**In-cluster** (all stateless):
- **ADOT Collector** (Deployment) — receives OTLP traces and metrics from services over gRPC, exports to X-Ray and CloudWatch EMF. Scales replicas independently based on trace volume. Memory-limited to prevent OOM under burst.
- **Fluent Bit** (DaemonSet) — one per node, tails `/var/log/containers/`, ships structured JSON to CloudWatch Logs. Battle-tested for Kubernetes log tailing with ~50MB memory footprint.
- **Canary CronJob** — runs existing pytest canary tests every 5 minutes, publishes results as CloudWatch custom metrics.

**AWS managed** (zero ops):
- **X-Ray** — distributed trace storage with 30-day retention. Auto-generated service map. Trace-to-log correlation via trace_id in CloudWatch.
- **CloudWatch Logs** — log aggregation with Insights queries. Retention configurable per environment.
- **CloudWatch Metrics** — Container Insights (pod CPU/memory/restarts) + custom metrics from ADOT EMF exporter.
- **CloudWatch Alarms** → SNS → Slack/PagerDuty.

### On-prem track (future)

Full OSS stack for environments without AWS managed services. Same application instrumentation, same two-collector pattern, different backends.

```mermaid
graph TB
    subgraph services ["Platform services"]
        xylem2["🪵 Xylem"]
        entmoot2["🌳 Entmoot"]
        warden2["🛡️ Warden"]
        roots2["🌱 Roots"]
    end

    subgraph collectors ["In-cluster collectors"]
        otel2["OTEL Collector<br/><i>Deployment — traces + metrics</i>"]
        fluentbit2["Fluent Bit<br/><i>DaemonSet — log tailing</i>"]
    end

    subgraph storage ["In-cluster storage"]
        tempo["Tempo<br/><i>Object-store-backed traces</i>"]
        loki["Loki<br/><i>Object-store-backed logs</i>"]
        prom["Prometheus<br/><i>TSDB metrics</i>"]
    end

    subgraph presentation ["Presentation + alerting"]
        grafana["Grafana<br/><i>Dashboards + explore</i>"]
        alertmgr["Alertmanager<br/><i>Route alerts to Slack/PagerDuty</i>"]
    end

    services -->|"OTLP gRPC"| otel2
    services -->|"stdout JSON"| fluentbit2
    services -->|"/metrics"| prom

    otel2 --> tempo
    fluentbit2 --> loki

    tempo --> grafana
    loki --> grafana
    prom --> grafana
    prom --> alertmgr

    style xylem2 fill:#BBF7D0,color:#000
    style entmoot2 fill:#DDD6FE,color:#000
    style warden2 fill:#BFDBFE,color:#000
    style roots2 fill:#FED7AA,color:#000
    style otel2 fill:#f5f5f5,color:#000
    style fluentbit2 fill:#f5f5f5,color:#000
    style prom fill:#f5f5f5,color:#000
    style tempo fill:#f5f5f5,color:#000
    style loki fill:#f5f5f5,color:#000
    style grafana fill:#f5f5f5,color:#000
    style alertmgr fill:#f5f5f5,color:#000
```

Fluent Bit on-prem supports fan-out to both Loki (internal observability) and enterprise SIEMs simultaneously via multiple `[OUTPUT]` blocks.

### What switches between tracks

Application code and instrumentation is identical. Only collector exporter config and backend deployment changes:

| Concern | AWS track | On-prem track | Switch mechanism |
|---------|-----------|---------------|-----------------|
| Logs | Fluent Bit → CloudWatch Logs | Fluent Bit → Loki (+ SIEM fan-out) | Fluent Bit `[OUTPUT]` plugin |
| Traces | ADOT → X-Ray | OTEL Collector → Tempo | Collector exporter config |
| Metrics | ADOT → CloudWatch EMF | OTEL Collector → Prometheus remote-write | Collector exporter config |
| Alerting | CloudWatch Alarms → SNS | Alertmanager → webhook | Helm values toggle |
| Dashboards | CloudWatch Dashboards | Grafana dashboards (ConfigMaps) | Separate Helm chart |

### Why two collectors instead of one

At 1,000 concurrent requests per component across 6+ services, each generating multiple trace spans (request entry, MCP tool calls, LLM invocations, DB queries), the ADOT Collector could see 10-50K spans/second. The batch processor buffers these in memory before flushing.

Combining log file tailing (unpredictable I/O, burst-sensitive) with trace buffering (memory-intensive) in a single process creates a compounding OOM risk. Separating them gives:

| Collector | Deployment | Scaling model | Memory profile |
|-----------|------------|---------------|----------------|
| **Fluent Bit** | DaemonSet (1 per node) | Scales with nodes | ~50MB, bounded by `Mem_Buf_Limit` per input |
| **ADOT/OTEL** | Deployment (N replicas) | Scales with trace volume | 512Mi-1Gi, bounded by `memory_limiter` processor |

The ADOT Deployment can scale replicas independently of node count, and the `memory_limiter` processor drops spans gracefully under extreme load rather than OOMing.

## Phase 0: Durable logs and automated canaries

The minimum to not be flying blind in production. Everything here builds on what already exists. Zero service code changes.

### Fluent Bit log shipping

Deploy Fluent Bit as a DaemonSet in `fangorn-observability`. One pod per node tails `/var/log/containers/fangorn-*.log` and ships structured JSON logs to the configured backend.

**Why Fluent Bit over Fluentd**: lower memory footprint (critical at scale), native CloudWatch and Loki outputs, widely adopted in EKS environments.

**AWS configuration** (CloudWatch output):

```yaml
# Fluent Bit pipeline — AWS track
[INPUT]
    Name              tail
    Path              /var/log/containers/fangorn-*.log
    Parser            cri
    Tag               kube.*
    Mem_Buf_Limit     5MB
    Skip_Long_Lines   On

[FILTER]
    Name              kubernetes
    Match             kube.*
    Merge_Log         On        # Parse JSON from log field
    K8S-Logging.Parser On
    Labels            On
    Annotations       Off

[OUTPUT]
    Name              cloudwatch_logs
    Match             kube.*
    region            ${AWS_REGION}
    log_group_name    /fangorn/${FANGORN_ENV}/platform
    log_stream_prefix ${HOSTNAME}-
    auto_create_group true
    log_format        json/emf
```

**On-prem configuration** (Loki + SIEM forwarding):

```yaml
# Fluent Bit pipeline — on-prem track
# Primary: Loki for internal observability
[OUTPUT]
    Name              loki
    Match             kube.*
    Host              loki.fangorn-observability.svc
    Port              3100
    Labels            namespace=$kubernetes['namespace_name'], service=$kubernetes['labels']['app.kubernetes.io/name']
    Auto_Kubernetes_Labels Off

# Secondary: Enterprise SIEM (enabled per deployment)
# Splunk example
[OUTPUT]
    Name              splunk
    Match             kube.*
    Host              ${SIEM_HOST}
    Port              ${SIEM_PORT}
    Splunk_Token      ${SIEM_TOKEN}
    TLS               On

# Syslog example (Sentinel, QRadar, ArcSight)
[OUTPUT]
    Name              syslog
    Match             kube.*
    Host              ${SIEM_HOST}
    Port              ${SIEM_PORT}
    Mode              tcp
    Syslog_Format     rfc5424
    Syslog_Hostname_key kubernetes['pod_name']
    Syslog_Appname_key kubernetes['labels']['app.kubernetes.io/name']
```

The `[INPUT]` and `[FILTER]` sections are identical between tracks. Only the `[OUTPUT]` changes. Fluent Bit supports multiple simultaneous outputs — on-prem deployments can fan out logs to Loki (internal observability) and one or more enterprise SIEMs (compliance, SOC) simultaneously. Common SIEM targets:

| SIEM | Fluent Bit output plugin | Protocol |
|------|--------------------------|----------|
| Splunk | `splunk` | HEC (HTTP Event Collector) |
| Microsoft Sentinel | `syslog` or `azure_logs_ingestion` | Syslog RFC 5424 / DCR |
| IBM QRadar | `syslog` | Syslog RFC 5424 |
| Elastic SIEM | `es` (Elasticsearch) | HTTPS |
| Generic | `forward` (Fluentd protocol) or `kafka` | TCP / Kafka |

SIEM output configuration is injected via Helm values at deployment time. The observability chart exposes a `fluentbit.additionalOutputs` list that renders arbitrary `[OUTPUT]` blocks, so new SIEM integrations don't require chart changes.

**Log retention policy** (AWS):

| Environment | Retention | Mechanism |
|-------------|-----------|-----------|
| dev | 7 days | CloudWatch log group retention |
| integ | 30 days | CloudWatch log group retention |
| prod | 1 year | CloudWatch log group retention + S3 export for archive |

CloudWatch Logs Insights replaces LogQL for ad-hoc queries:

```
# CloudWatch Insights — find errors for a specific trace
fields @timestamp, @message
| filter trace_id = "abc123"
| filter level = "ERROR"
| sort @timestamp asc
```

### ADOT Collector for traces and metrics

Deploy ADOT (AWS Distro for OpenTelemetry) as a Deployment in `fangorn-observability`. Receives OTLP from all platform services over gRPC, exports traces to X-Ray and metrics to CloudWatch EMF.

```yaml
# ADOT Collector config — AWS track
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
      http:
        endpoint: 0.0.0.0:4318
  prometheus:
    config:
      scrape_configs:
        - job_name: fangorn-services
          kubernetes_sd_configs:
            - role: pod
          relabel_configs:
            - source_labels: [__meta_kubernetes_pod_annotation_prometheus_io_scrape]
              action: keep
              regex: "true"

processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 768
    spike_limit_mib: 256
  batch:
    timeout: 5s
    send_batch_size: 1024
    send_batch_max_size: 2048

exporters:
  awsxray:
    region: ${AWS_REGION}
    index_all_attributes: true
  awsemf:
    namespace: Fangorn
    region: ${AWS_REGION}
    log_group_name: /fangorn/${FANGORN_ENV}/metrics
    dimension_rollup_option: NoDimensionRollup
    metric_declarations:
      - dimensions: [["service", "method", "status"]]
        metric_name_selectors:
          - "fangorn_http_requests_total"
          - "fangorn_http_request_duration_seconds"
      - dimensions: [["service", "server", "tool", "status"]]
        metric_name_selectors:
          - "fangorn_mcp_tool_calls_total"
          - "fangorn_mcp_tool_call_duration_seconds"
      - dimensions: [["mode", "model", "status"]]
        metric_name_selectors:
          - "fangorn_executions_total"
          - "fangorn_execution_duration_seconds"
      - dimensions: [["service", "model", "direction"]]
        metric_name_selectors:
          - "fangorn_llm_tokens_total"

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [awsxray]
    metrics:
      receivers: [otlp, prometheus]
      processors: [memory_limiter, batch]
      exporters: [awsemf]
```

**On-prem equivalent** — same OTEL Collector with different exporters:

```yaml
# OTEL Collector config — on-prem track
exporters:
  otlp/tempo:
    endpoint: tempo.fangorn-observability.svc:4317
    tls:
      insecure: true
  prometheusremotewrite:
    endpoint: http://prometheus.fangorn-observability.svc:9090/api/v1/write

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch]
      exporters: [otlp/tempo]
    metrics:
      receivers: [otlp, prometheus]
      processors: [memory_limiter, batch]
      exporters: [prometheusremotewrite]
```

### Automated canary CronJob

The existing integration test suite (`packages/tests/integration/`) is a natural starting point for production canaries, but not all test stages are reusable as-is. The tests were designed for single-developer local clusters, not multi-user production environments.

#### Reusability analysis of existing test stages

| Stage | Read-only | Creates resources | Cleanup | Production-safe |
|-------|-----------|-------------------|---------|-----------------|
| **Canary** | Yes | No | N/A | Yes — reuse as-is |
| **Component** | No | Agents, datasets, executions | Partial — agents and datasets cleaned, executions and S3 artifacts leak | Needs work |
| **Capability** | No | Many (cross-service workflows) | Inconsistent | Not ready |

**Canary tests** (`packages/tests/integration/canary/`) are fully read-only: health endpoint checks, socket connectivity, MCP reachability. Zero state mutation. Safe to run every 5 minutes indefinitely in any environment.

**Component tests** (`packages/tests/integration/components/`) create and delete resources per test (agents, datasets), but leak execution records into PostgreSQL, Argo workflow history, MLflow experiment runs, and S3 artifacts (Parquet files under `s3://bucket/xylem/ws-{id}/`). Running these every 30 minutes would accumulate ~2,800 orphaned execution records per day plus uncleaned S3 artifacts.

**Capability tests** (`packages/tests/integration/capabilities/`) are the heaviest — cross-service workflows that create multiple workspaces, datasets, agents, and executions per test. Cleanup is inconsistent across tests. Some use `try/finally` blocks; others don't clean up execution traces, Argo workflows, or KServe InferenceServices. Not suitable for frequent automated runs without significant cleanup work.

#### Tiered canary strategy

Rather than forcing all test stages into production canaries, use a tiered approach that matches test safety to frequency:

| Tier | Tests | Frequency | CronJob | Resource impact |
|------|-------|-----------|---------|-----------------|
| **Heartbeat** | Canary (existing, read-only) | Every 5 min | `fangorn-canary` | Zero — health checks only |
| **Smoke** | Purpose-built production-safe checks | Every 30 min | `fangorn-smoke` | Minimal — dedicated canary workspace with TTL |
| **Synthetic** | Adapted component/capability tests | Every 2-6 hours or on-deploy | `fangorn-synthetic` | Moderate — isolated workspace, full cleanup |

**Heartbeat** runs the existing canary tests unmodified. This is phase 0.

**Smoke** is a new, purpose-built test set that goes beyond health checks but is designed for production from the start: authenticate a user, create a dataset, query it, delete it, verify deletion. Each operation validates a service is not just alive but functional. The key difference from component tests: smoke tests are explicitly designed for zero-leak (dedicated canary workspace, full resource cleanup including execution records and S3 artifacts, idempotent assertions).

**Synthetic** adapts existing component and capability tests for periodic deep validation. This requires:
1. **Dedicated canary workspace** — created on first run, isolated from user workspaces. All canary resources scoped here.
2. **Workspace TTL / garbage collection** — a cleanup job that periodically purges the canary workspace's execution records, S3 artifacts, Argo workflow history, and MLflow experiments. Simpler than fixing cleanup in every individual test.
3. **`@pytest.mark.production_safe`** marker — opt-in for component/capability tests that have been audited for full cleanup. Gradually expand coverage.

#### What needs to change for component/capability reuse

The current resource lifecycle gaps:

| Resource | Created by | Cleaned up | Fix needed |
|----------|-----------|------------|------------|
| Agents | Component tests | Yes (fixture teardown) | None |
| Datasets | Component/capability tests | Yes (fixture teardown) | None |
| Execution records | All LLM tests | No — accumulate in PostgreSQL | Add execution cleanup fixture or workspace GC |
| S3 artifacts | All tool invocations | No — orphaned Parquet files | Delete via execution record's `result_location` |
| Argo workflows | Async executions | No — workflow history grows | Argo workflow TTL policy or explicit deletion |
| MLflow experiments | LLM tests | No — experiment runs persist | MLflow experiment cleanup or retention policy |

The cleanest fix is **workspace-level garbage collection** rather than per-test cleanup: a CronJob that runs after synthetic tests and purges the canary workspace. This avoids modifying every existing test and handles the "cleanup failed halfway" case gracefully.

#### CronJob specification

```yaml
# Tier 1: Heartbeat — existing canary tests, read-only
apiVersion: batch/v1
kind: CronJob
metadata:
  name: fangorn-canary
  namespace: fangorn-platform
spec:
  schedule: "*/5 * * * *"
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 5
  jobTemplate:
    spec:
      activeDeadlineSeconds: 120
      template:
        spec:
          containers:
            - name: canary
              image: fangorn-platform:latest
              command:
                - python
                - -m
                - packages.observability.canary_runner
              env:
                - name: CANARY_BASE_URL
                  value: "http://fangorn-gateway.fangorn-infrastructure.svc"
                - name: CANARY_STAGE
                  value: "canary"
                - name: CANARY_METRICS_BACKEND
                  value: "cloudwatch"  # or "pushgateway" for on-prem
                - name: AWS_REGION
                  value: "us-east-1"
          restartPolicy: Never
```

The `CANARY_STAGE` env var maps to pytest paths:

```python
STAGE_PATHS = {
    "canary": "packages/tests/integration/canary/",
    "smoke": "packages/tests/integration/smoke/",  # New, purpose-built
    "synthetic": "packages/tests/integration/ -m production_safe",
}
```

#### Canary metrics

**Canary runner** (`packages/observability/canary_runner.py`): wraps pytest execution, parses results, emits metrics per stage:

| Metric | Type | Labels/Dimensions |
|--------|------|-------------------|
| `fangorn/canary/check_success` | Gauge | `check_name`, `stage` |
| `fangorn/canary/check_duration_seconds` | Gauge | `check_name`, `stage` |
| `fangorn/canary/last_success_timestamp` | Gauge | `stage` |
| `fangorn/canary/total_checks` | Gauge | `stage`, `result` |

On AWS, published via `aws cloudwatch put-metric-data` using the IRSA role. On-prem, pushed to Prometheus Pushgateway. The `stage` dimension enables independent alerting — heartbeat failures are critical, smoke failures are warning, synthetic failures trigger investigation.

### Basic alerting

**AWS track** — CloudWatch Alarms → SNS topic → Slack webhook (or PagerDuty integration):

| Alarm | Condition | Action |
|-------|-----------|--------|
| `CanaryFailing` | `check_success == 0` for 10 minutes | SNS → Slack critical |
| `CanaryStale` | No `last_success_timestamp` update in 15 minutes | SNS → Slack warning |
| `PodCrashLooping` | Container Insights restart count > 0 in 15m window | SNS → Slack critical |
| `PodOOMKilled` | Container Insights OOMKill event | SNS → Slack critical |

**On-prem track** — Prometheus Alertmanager with equivalent rules:

```yaml
groups:
  - name: fangorn-canary
    rules:
      - alert: CanaryFailing
        expr: fangorn_canary_check_success == 0
        for: 10m
        labels:
          severity: critical
        annotations:
          summary: "Canary check {{ $labels.check_name }} failing for 10m"

      - alert: CanaryStale
        expr: time() - fangorn_canary_last_success_timestamp > 900
        labels:
          severity: warning
        annotations:
          summary: "No successful canary run in 15 minutes"

  - name: fangorn-pods
    rules:
      - alert: PodCrashLooping
        expr: rate(kube_pod_container_status_restarts_total{namespace=~"fangorn-.*"}[15m]) > 0
        for: 5m
        labels:
          severity: critical

      - alert: PodOOMKilled
        expr: kube_pod_container_status_last_terminated_reason{namespace=~"fangorn-.*", reason="OOMKilled"} == 1
        labels:
          severity: critical

      - alert: PodNotReady
        expr: kube_pod_status_ready{namespace=~"fangorn-.*", condition="true"} == 0
        for: 5m
        labels:
          severity: warning
```

## Phase 1: Service metrics and dashboards

### Service metrics exposure

Add a `/metrics` endpoint to each Python service using `prometheus-client`. Heartwood provides a shared setup function.

```python
# heartwood/observability/metrics.py
from prometheus_client import Counter, Histogram

REQUEST_COUNT = Counter(
    "fangorn_http_requests_total",
    "Total HTTP requests",
    ["service", "method", "path", "status"],
)

REQUEST_DURATION = Histogram(
    "fangorn_http_request_duration_seconds",
    "HTTP request duration",
    ["service", "method", "path"],
    buckets=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0],
)

MCP_TOOL_CALL_COUNT = Counter(
    "fangorn_mcp_tool_calls_total",
    "Total MCP tool calls",
    ["service", "server", "tool", "status"],
)

MCP_TOOL_CALL_DURATION = Histogram(
    "fangorn_mcp_tool_call_duration_seconds",
    "MCP tool call duration",
    ["service", "server", "tool"],
    buckets=[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0],
)

LLM_TOKEN_USAGE = Counter(
    "fangorn_llm_tokens_total",
    "LLM token usage",
    ["service", "model", "direction"],  # direction: input/output
)

EXECUTION_COUNT = Counter(
    "fangorn_executions_total",
    "Agent executions",
    ["mode", "model", "status"],  # status: completed/failed/cancelled
)

EXECUTION_DURATION = Histogram(
    "fangorn_execution_duration_seconds",
    "Agent execution duration",
    ["mode", "model"],
    buckets=[1, 5, 10, 30, 60, 120, 300, 600],
)
```

**FastAPI middleware** (added via `instrument_fastapi()`): increments `REQUEST_COUNT` and observes `REQUEST_DURATION` on every request. Existing OTEL instrumentation is untouched — they serve different purposes (distributed tracing vs. aggregate dashboards).

The ADOT Collector scrapes these `/metrics` endpoints via its `prometheus` receiver (already configured in phase 0) and exports to CloudWatch EMF. On-prem, Prometheus scrapes them directly.

### Dashboards

**AWS track** — CloudWatch Dashboards (provisioned by CDK):

**On-prem track** — Grafana dashboards (provisioned as ConfigMaps):

Both tracks provide the same four views:

**1. Service health** — overview for on-call:
- Pod status grid (running/pending/failed) across all namespaces
- Container restart rate by service (15m window)
- Memory and CPU utilization vs. limits
- Canary check status (green/red grid)

**2. Request flow** — RED metrics:
- Request rate by service (req/s)
- Error rate by service and status code (%)
- P50/P95/P99 latency by service
- Top-N slowest endpoints

**3. Agent execution** — product health:
- Execution count by mode and model
- Success/failure rate by mode
- Execution duration P50/P95 by mode
- Tool call frequency heatmap (which MCP tools are used most)
- Token consumption by model (input vs. output)
- Cost estimate by model (derived from token counters + pricing)

**4. Infrastructure** — backing services:
- PostgreSQL: active connections, query duration, dead tuples
- Valkey: memory usage, connected clients, command rate
- S3: request rate and error rate (from application-side metrics)
- Envoy Gateway: upstream connection pool, request rate, 4xx/5xx rate

### Additional alert rules

**AWS track** (CloudWatch Alarms):

| Alarm | Metric | Threshold | Period |
|-------|--------|-----------|--------|
| `HighErrorRate` | `fangorn_http_requests_total` where status 5xx / total | > 5% | 5m for 5m |
| `HighLatency` | `fangorn_http_request_duration_seconds` P99 | > 10s | 5m for 5m |
| `ExecutionFailureSpike` | `fangorn_executions_total` where status=failed / total | > 30% | 15m for 10m |
| `HighTokenBurn` | `fangorn_llm_tokens_total` rate | > 1M/hour | 1h for 30m |

**On-prem track** (Prometheus Alertmanager):

```yaml
groups:
  - name: fangorn-slos
    rules:
      - alert: HighErrorRate
        expr: |
          sum(rate(fangorn_http_requests_total{status=~"5.."}[5m])) by (service)
          /
          sum(rate(fangorn_http_requests_total[5m])) by (service)
          > 0.05
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "{{ $labels.service }} error rate above 5% for 5m"

      - alert: HighLatency
        expr: |
          histogram_quantile(0.99, rate(fangorn_http_request_duration_seconds_bucket[5m]))
          > 10
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "{{ $labels.service }} P99 latency above 10s"

      - alert: ExecutionFailureSpike
        expr: |
          sum(rate(fangorn_executions_total{status="failed"}[15m])) by (mode)
          /
          sum(rate(fangorn_executions_total[15m])) by (mode)
          > 0.3
        for: 10m
        labels:
          severity: warning
        annotations:
          summary: "{{ $labels.mode }} execution failure rate above 30%"

      - alert: HighTokenBurn
        expr: |
          sum(rate(fangorn_llm_tokens_total[1h])) by (model)
          > 1000000
        for: 30m
        labels:
          severity: warning
        annotations:
          summary: "{{ $labels.model }} consuming >1M tokens/hour"
```

## Phase 2: Execution analytics pipeline

This phase bridges operational data into product intelligence. Track-agnostic — works identically on AWS and on-prem.

### Enriched execution records

Extend Entmoot's `ExecutionRecord` to capture structured tool call traces alongside the existing fields:

```python
class ToolCallRecord(BaseModel):
    """Individual tool call within an execution."""

    tool_call_id: str
    mcp_server: str
    tool_name: str
    started_at: datetime
    completed_at: datetime
    status: str  # success / error / timeout
    input_tokens: int
    output_tokens: int
    dataset_ids: list[str]  # datasets created or consumed
    error_message: str | None = None
```

The execution record gains:
- `tool_calls: list[ToolCallRecord]` — ordered tool call chain
- `total_input_tokens: int` and `total_output_tokens: int`
- `estimated_cost_usd: float` — computed from token counts + model pricing
- `datasets_created: list[str]` — dataset IDs produced by this execution

This data already flows through SSE events (`TOOL_CALL_START`, `TOOL_CALL_COMPLETE`). The change is persisting it in structured form rather than discarding it after the stream closes.

### Analytics ETL

An Argo CronWorkflow runs daily (or on-demand), joining execution records with trace span data to produce analytical Parquet files on S3:

```
s3://fangorn-{env}-data/observability/analytics/
  executions/         # One Parquet file per day
    dt=2026-03-21/
      executions.parquet   # Denormalized: execution + tool calls + tokens + cost
  tool_usage/
    dt=2026-03-21/
      tool_usage.parquet   # Per-tool aggregates: call count, P50/P95 latency, error rate
  model_usage/
    dt=2026-03-21/
      model_usage.parquet  # Per-model aggregates: token consumption, cost, success rate
```

**ETL logic**: Python script using the existing DuckDB engine and PostgreSQL connection:

1. Query `execution_records` table for new rows since last run
2. Query X-Ray (AWS) or Tempo (on-prem) API for trace spans matching those `execution_id`s
3. Join and denormalize into the schema above
4. Write Parquet to S3 using PyArrow
5. Log run metadata to MLflow as an experiment (for tracking ETL health)

**Queryable via Xylem**: The analytics Parquet files are registered as datasets in the catalog. Analysts (or agents) can query them through the standard DuckDB query engine: "show me the top 10 most expensive queries this week" or "which MCP tools have the highest error rate."

### User feedback endpoint

Add to Entmoot API:

```
POST /api/v1/executions/{execution_id}/feedback
{
    "rating": 4,           # 1-5 scale
    "useful": true,        # binary signal
    "correction": "...",   # optional free-text
    "tags": ["accurate", "slow"]  # optional categorical
}
```

Stored in PostgreSQL alongside the execution record. Included in the analytics ETL export. Becomes ground truth for:
- Eval scenario curation (high-rated real queries become new eval scenarios)
- Model comparison (which model gets better user ratings?)
- Training data selection (positive feedback + high judge score = training candidate)

## Phase 3: Continuous eval and regression detection (future)

> This phase is outlined for completeness. Implementation depends on phases 0-2.

### Production query sampling

Periodically sample execution records (configurable rate, e.g., 5% of completed executions) and run them through the existing LLM-as-judge pipeline. Store results in MLflow experiments alongside the manually triggered eval baselines.

### Automated regression detection

Argo CronWorkflow (nightly or on-deploy) that:
1. Runs a core subset of GRAFT + Answer Quality scenarios
2. Compares against the current stored baseline using `compare_baselines()`
3. If statistically significant regression detected (p < 0.05), fires an alert
4. Stores all results in MLflow for historical tracking

### A/B model evaluation

Shadow-route a configurable percentage of production queries to a candidate model. Both the production and candidate results go through the judge pipeline. Dashboard shows quality/cost/latency comparison. Promotion decision is data-driven.

## Namespace and resource layout

### AWS track

| Component | Namespace | Type | Storage | Retention |
|-----------|-----------|------|---------|-----------|
| ADOT Collector | `fangorn-observability` | Deployment | Stateless | N/A |
| Fluent Bit | `fangorn-observability` | DaemonSet | Stateless | N/A |
| Canary CronJob | `fangorn-platform` | CronJob | N/A | Job history: 3 success, 5 fail |
| X-Ray | AWS managed | — | — | 30 days |
| CloudWatch Logs | AWS managed | — | — | 7d dev, 30d integ, 1y prod |
| CloudWatch Metrics | AWS managed | — | — | 15 months (standard) |
| Analytics ETL | `fangorn-mlops` | Argo CronWorkflow | Output: S3 | Parquet lifecycle follows data bucket policy |

### On-prem track (additional components)

| Component | Namespace | Type | Storage | Retention |
|-----------|-----------|------|---------|-----------|
| Tempo | `fangorn-observability` | Deployment | WAL: local, blocks: object store | 7d hot, 30d total |
| Loki | `fangorn-observability` | Deployment | Index: local, chunks: object store | 7d hot, 30d warm, 1y archive |
| Prometheus | `fangorn-observability` | Deployment | TSDB: local 50Gi | 15d |
| Alertmanager | `fangorn-observability` | Deployment | ConfigMap | N/A |
| Grafana | `fangorn-observability` | Deployment | ConfigMaps + 1Gi state | N/A |
| Pushgateway | `fangorn-observability` | Deployment | Stateless | N/A |

## IRSA and permissions

No new IRSA roles for the AWS track. The existing `fangorn-{env}-platform` role needs additional permissions for:
- ADOT: `xray:PutTraceSegments`, `xray:PutTelemetryRecords`, `cloudwatch:PutMetricData`, `logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents`
- Fluent Bit: `logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents`

These can be added to the existing platform role, or scoped to a dedicated `fangorn-{env}-observability` IRSA role if least-privilege is required.

CloudWatch Alarms and SNS topics are provisioned by CDK in the observability stack.

## Trade-offs

| Decision | Trade-off |
|----------|-----------|
| X-Ray over Tempo for AWS | X-Ray uses segments/subsegments model, not OpenTelemetry spans — ADOT handles translation. Default sampling (1/sec + 5%) needs tuning for high-throughput. Gain: zero in-cluster trace storage, 30-day retention, native CloudWatch integration, auto service map. |
| CloudWatch Logs over Loki for AWS | Lose LogQL and native Grafana trace-to-log correlation. Gain zero ops overhead and native AWS integration. CloudWatch Insights is sufficient for operational queries. |
| CloudWatch Metrics over Prometheus for AWS | Lose PromQL richness. Gain Container Insights for free, no TSDB management. AMP is available as a middle ground if PromQL becomes essential. |
| Two collectors over one | More pods, but clear failure isolation. Fluent Bit OOM doesn't kill trace collection. ADOT memory spike doesn't stall log shipping. Each scales independently. |
| SIEM fan-out via Fluent Bit | On-prem deployments can send logs to Loki and enterprise SIEMs simultaneously. Additional outputs configured via Helm values, no chart changes required. |
| Single S3 bucket with prefixes | Simpler IRSA, but observability data shares lifecycle with application data. Separate bucket is easy to add if retention policies diverge significantly. |
| DuckDB for analytics over a dedicated OLAP | Sufficient for initial scale. Already in the stack. Swap to ClickHouse or Athena if query volume or data size demands it. |
| Canary CronJob over external uptime monitor | Runs inside the cluster, so can't detect cluster-level outages. Add an external ping (Route 53 health check) as a complement for production. |

## Migration path

1. **Phase 0** deploys alongside the existing observability chart with zero service code changes. Fluent Bit reads stdout that's already structured JSON. ADOT receives OTLP that services already emit. Canary runner wraps existing pytest tests. ADOT replaces the existing OTEL Collector (same OTLP receiver, different exporters).
2. **Phase 1** requires adding `prometheus-client` to Heartwood dependencies and a metrics middleware to `instrument_fastapi()`. Existing OTEL instrumentation is untouched. ADOT gains a Prometheus scrape receiver for `/metrics` endpoints.
3. **Phase 2** requires Entmoot schema changes (new columns on execution records). Migration via Alembic. Analytics ETL is a new Argo workflow, no existing service changes.

## Related documentation

- [Autonomous platform evolution](autonomous-platform-evolution.md) — fleet agents that consume execution analytics
- Infrastructure CLAUDE.md — Helm chart and Flux deployment patterns

# Zero-downtime rolling upgrades

> **Status:** Draft
> **Components:** Infra, Xylem, Heartwood, Roots, Entmoot
> **Last updated:** March 2026

## Overview

This document describes the changes needed to support zero-downtime rolling upgrades of the Fangorn platform. The goal is a deployment model where all container images are built from a single monorepo commit and rolled out via Kubernetes rolling updates, with services retrying through transient unavailability as pods restart.

## Current state

### What works

- **No persistent inter-service connections.** Xylem's `MCPConnector` creates a new SSE/Streamable HTTP connection per tool call via an `@asynccontextmanager` pattern (`connector.py:98-141`). There are no long-lived connections between services that would go stale during a pod restart.
- **Heartwood is a build-time library, not a runtime service.** Pydantic model changes are baked into every container image. If all images are built from the same commit, there is no contract mismatch window during rollout.
- **httpx connection pooling is transparent.** Entmoot's `ClientPool` (`pool.py:46-68`) and Xylem's HTTP clients handle TCP connection reuse automatically. Stale connections to a terminated pod are discarded by the pool.
- **Failure counter resets on success.** After a successful tool invocation, Xylem resets `consecutive_failures = 0` and sets `health_status = HEALTHY` (`gateway.py:432-436`).

### What breaks

#### 1. Roots pods pass readiness before lifespan discovery completes

Roots MCP servers perform blocking service discovery in their async lifespan (WFS capability introspection, ESRI service enumeration) before yielding to serve requests. The `/health` endpoint is served by the Starlette app, which starts *before* the lifespan yields.

Kubernetes readiness probe configuration (`_helpers.tpl:521-528`):

```yaml
readinessProbe:
  httpGet:
    path: /health
    port: http
  initialDelaySeconds: 10
  periodSeconds: 10
  timeoutSeconds: 5
  failureThreshold: 3
```

A Roots pod can pass its readiness probe while discovery is still running, causing Xylem to route tool calls to a pod that returns errors.

#### 2. Xylem has no transient retry, and the failure threshold blacklists servers

`GatewayService.invoke_tool()` (`gateway.py:438-444`) increments `consecutive_failures` on every `ServerUnreachableError` and marks the server `UNREACHABLE` after 3 failures (configurable via `failure_threshold`). There is no retry — the error propagates immediately.

During a rolling restart, a Roots server with one replica has a window where the old pod is terminating and the new pod is starting. Three tool calls landing in this window permanently blacklist the server until the next health check cycle runs.

#### 3. No startup probes

The Helm template defines only readiness and liveness probes. Without a startup probe, Kubernetes cannot distinguish "still initializing" from "unhealthy." A Roots server with slow discovery (cold WFS endpoint, large ESRI catalog) could be killed by the liveness probe before initialization completes.

Liveness probe timing (`_helpers.tpl:513-520`): 30s initial delay + 3 failures x 30s period = **120s maximum** before the pod is killed and restarted.

#### 4. In-flight SSE streams break with no recovery

Two SSE streaming paths are at risk:

**Entmoot to client (user-facing):** `POST /agents/{agent_id}/invoke/stream` returns `text/event-stream`. If the Entmoot pod restarts mid-execution, the stream drops. There is no resumption protocol — the execution is partially complete with no way to recover.

**Entmoot to Xylem (tool progress):** `invoke_tool_stream()` in `xylem.py:323-397` parses SSE events from Xylem. On `httpx.ConnectError` it falls back to non-streaming `invoke_tool()` — this handles the *connection failure* case. But if the stream breaks *mid-response* (pod dies after connection is established), the exception surfaces as a tool error to the LLM with guidance "You may retry ONCE."

#### 5. No deployment strategy configured

The `fangorn` Helm chart does not set a deployment strategy for MCP servers. Kubernetes defaults to `RollingUpdate` with 25% `maxUnavailable`. For single-replica deployments (typical for roots servers in dev/staging), this means 100% unavailability during the rollover.

No `PodDisruptionBudget` exists for any Fangorn service.

## Design

The upgrade model is **scale-up-then-replace**: new pods start alongside old pods, prove healthy, then old pods drain. This requires changes at three layers.

### Layer 1: Kubernetes (make pods start correctly)

#### Startup probes for Roots servers

Add a startup probe with generous timing to allow lifespan discovery to complete without liveness killing the pod:

```yaml
startupProbe:
  httpGet:
    path: /health
    port: http
  initialDelaySeconds: 5
  periodSeconds: 5
  failureThreshold: 24  # 5 + (24 * 5) = 125s max startup
```

While the startup probe is running, Kubernetes disables both readiness and liveness probes.

#### Readiness gates on lifespan completion

The `/health` endpoint must return `503 Service Unavailable` until the MCP server's lifespan has yielded. This requires a change in Heartwood's `FangornMCP` server to track initialization state:

```python
# In FangornMCP
self._ready = False


@asynccontextmanager
async def lifespan(self, app):
    async with self._user_lifespan(app) as ctx:
        self._ready = True
        yield ctx
    self._ready = False


async def health(self, request):
    if not self._ready:
        return JSONResponse({"status": "initializing"}, status_code=503)
    return JSONResponse({"status": "healthy"})
```

This ensures a pod is only marked Ready after its service discovery, client initialization, and tool registration are complete.

#### Deployment strategy

Configure all platform services for zero-downtime rollouts:

```yaml
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxUnavailable: 0
    maxSurge: 1
```

`maxUnavailable: 0` ensures the old pod stays running until the new pod passes readiness. `maxSurge: 1` allows one extra pod during the transition. For single-replica services, this means the new pod starts alongside the old one, proves ready, then the old pod terminates.

#### Pod disruption budgets

Add PDBs for all platform services to prevent voluntary disruptions (node drains, cluster upgrades) from taking down all replicas simultaneously:

```yaml
apiVersion: policy/v1
kind: PodDisruptionBudget
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app.kubernetes.io/component: <component>
```

#### Graceful shutdown

Ensure pods handle `SIGTERM` correctly with a termination grace period that allows in-flight requests to complete. Uvicorn already handles `SIGTERM` with graceful shutdown. Configure `terminationGracePeriodSeconds: 30` (default) and add a `preStop` hook to deregister from the load balancer before draining:

```yaml
lifecycle:
  preStop:
    exec:
      command: ["sleep", "5"]  # Allow LB to deregister before shutdown
```

### Layer 2: Xylem (survive transient failures)

#### Transient retry in MCPConnector

Add a short retry loop for connection failures in `MCPConnector._connect()`. This handles the window where a Roots pod is terminating and the replacement is starting:

```python
async def _connect_with_retry(
    self,
    registration: ServerRegistration,
    context: RequestContext,
    max_retries: int = 2,
    backoff: float = 1.0,
) -> AsyncContextManager[ClientSession]:
    last_error = None
    for attempt in range(max_retries + 1):
        try:
            return self._connect(registration, context)
        except ServerUnreachableError as e:
            last_error = e
            if attempt < max_retries:
                await asyncio.sleep(backoff * (attempt + 1))
    raise last_error
```

This retry is internal to the connector — `GatewayService` still sees a single success or failure. The failure counter should only increment after retries are exhausted.

#### Separate transient vs persistent failure tracking

Distinguish between a server that is temporarily unavailable (pod restarting) and one that is persistently down (misconfigured, crashed):

- **Transient failure** (`ServerUnreachableError` after retries): increment counter, set `DEGRADED`
- **Persistent failure** (counter >= threshold): set `UNREACHABLE`, skip in tool routing
- **Recovery**: any successful call resets counter to 0 and status to `HEALTHY` (already implemented)

The existing threshold of 3 is reasonable. With 2 internal retries per call, a server must fail 3 separate call attempts (each with 2 retries = 9 total connection attempts) before being blacklisted.

#### Health check on DEGRADED servers

When invoking a tool on a `DEGRADED` server, run a health check first. If the health check passes, reset the counter before attempting the invocation:

```python
if registration.health_status == HealthStatus.DEGRADED:
    health = await self.connector.health_check(registration)
    if health == HealthStatus.HEALTHY:
        registration.consecutive_failures = 0
        registration.health_status = HealthStatus.HEALTHY
        await self.registry.put_server(registration)
```

### Layer 3: Entmoot (survive mid-execution disruptions)

#### SSE stream reconnection is out of scope

Reconnecting a broken SSE stream mid-execution would require: (a) idempotent execution IDs, (b) server-side event buffering, (c) client-side cursor tracking. This is significant complexity for a scenario that only arises if the Entmoot pod itself restarts mid-execution.

The existing behavior is acceptable for now:
- Tool streaming fallback to non-streaming on `ConnectError` already works
- Mid-stream breaks surface as tool errors with "You may retry ONCE" guidance
- The LLM agent can recover by re-invoking the tool

If execution durability is needed later, GRAFT checkpointing provides a better path than SSE reconnection.

#### Error guidance for transient failures

Transient 5xx responses are retried by the shared HTTP client pool. Verify that
an exhausted retry surfaces a structured `SERVICE_UNAVAILABLE` error when Xylem
returns 503 during a rollout.

## Rollout sequence

With these changes, a rolling upgrade proceeds as:

1. **Build** all images from one monorepo commit (single SHA)
2. **Push** images to ECR
3. **Flux detects** new image tags, begins HelmRelease reconciliation
4. **For each Deployment**, Kubernetes creates a new pod (`maxSurge: 1`)
5. **New pod starts**, lifespan runs discovery, `/health` returns 503
6. **Startup probe** allows up to 125s for initialization
7. **Readiness probe** passes only after lifespan yields (discovery complete)
8. **Old pod receives SIGTERM**, `preStop` sleep allows LB deregistration
9. **Old pod drains** in-flight requests during graceful shutdown (30s)
10. **During the overlap**, both old and new pods serve traffic — no gap

If a tool call hits a pod mid-restart, Xylem's connector retries twice with backoff. If all retries fail, the failure counter increments but does not immediately blacklist the server. The next successful call resets the counter.

## Rollback

If the new version is broken (canary fails, errors spike):

```bash
# Flux: revert image tag in platform.yaml, apply
kubectl apply -f clusters/{env}/platform.yaml
flux reconcile helmrelease fangorn -n fangorn-platform --force

# Manual: roll back the Helm release
helm rollback fangorn -n fangorn-platform
```

The same rolling update mechanics apply in reverse — old version scales up, new version drains.

## Testing plan

1. **Unit tests**: Retry logic in `MCPConnector`, health-gated readiness in `FangornMCP`
2. **Integration tests**: New canary test that verifies `/health` returns 503 during startup, 200 after ready
3. **Rollout simulation**: Deploy a version, then deploy a new version while running a continuous tool invocation loop. Verify zero errors reach the client.
4. **Failure injection**: Kill a Roots pod mid-invocation, verify Xylem retries and the tool call succeeds against the replacement pod.

## Dependencies

- Heartwood: readiness gating in `FangornMCP`
- Xylem: connector retry, degraded-server health check
- Helm: startup probes, deployment strategy, PDBs, preStop hooks
- No changes to Entmoot, Warden, or Roots application code

## Related documents

- Infrastructure hardening — PDBs, HPA, security contexts
- [Production observability](../q2/production-observability.md) — canary automation, alerting

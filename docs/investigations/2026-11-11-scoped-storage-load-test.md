# Investigation: Do workspace-scoped storage credentials scale?

**Date**: 2026-11-11
**Subsystem**: `heartwood` (`WorkspaceCredentialProvider`), `xylem` (REST reads)
**Status**: Resolved: cost grows with workspaces, not users, and stays well inside STS limits
**Tickets**: `upstream#1044` (Track B: scoped storage access), `upstream!991`
**Source**: `packages/tests/loadtest/scoped_storage_locustfile.py` against review11 with
`storage.scopedCredentials: true`

## Question

With scoped credentials on, every read of workspace data signs with a short-lived
session of the `workspace-reader` role, tagged with that workspace. Does that hold up
with many users and many workspaces, or does `sts:AssumeRole` become a bottleneck?

## How a read gets its credentials

Sessions are cached **per workspace, per server process**, and shared by everyone in
that workspace. Only the first read of a workspace on a process calls STS. The
session is refreshed at 80% of its one-hour lifetime.

```mermaid
sequenceDiagram
    participant U as User (any of N in the workspace)
    participant X as Xylem process
    participant STS as AWS STS
    participant S3 as S3
    U->>X: GET /datasets/{id}/data
    alt no cached session for this workspace
        X->>STS: AssumeRole(workspace-reader, tags: workspace_id, workspace_ns)
        STS-->>X: 1h session, read-only, this workspace's prefixes
    end
    X->>S3: GetObject (signed with the workspace session)
    S3-->>X: allowed only inside the workspace
    X-->>U: rows
```

So the expected STS cost is **one call per workspace per process**, roughly every
48 minutes. The number of users doesn't change it.

## Method

| | |
|---|---|
| Environment | review11 (EKS), branch of `upstream!991`, flag on; 2 Xylem pods, 1 worker each |
| Setup | 200 team workspaces, one 2,000-row dataset each |
| Load | 40 users for about 8 minutes of reads after setup. `SkewedReader` picks a workspace with a Zipf-like spread (a few hot, a long tail); `ColdSweep` walks every workspace in turn. Each pick reads `/schema`, `/data` and `/data/arrow`. |
| Measured | Locust latency and failures; `AssumeRole` events for the reader role from CloudTrail; Xylem logs for credential failures |
| Caveat | Review load balancers only accept CI runner IPs, so traffic went through a `kubectl port-forward` tunnel. Absolute latency includes the tunnel. |

## Results

| Measure | Result |
|---|---|
| Requests | **37,516, 0 failures, 0 × 503** |
| AssumeRole calls (CloudTrail) | **400 = 200 workspaces × 2 processes**, at most one per workspace per process |
| STS errors or throttling | **None** |
| Peak STS rate | 197 calls in one minute (about 3.3/s), while workspaces were first touched |
| First read of a workspace (p50) | 210–230 ms |
| Later reads (p50 / p95 / p99) | 140–150 / 190–220 / 250–300 ms |

**STS cost stops once each workspace has been read.** Each process made exactly one
call per workspace, then none for the rest of the run, while reads continued at about
78 requests a second.

![Workspaces holding a reader session per Xylem process: both climb to 200 within three minutes and stay flat](2026-11-11-scoped-storage-load-test/assume-role-per-process.svg)

**A first read costs about 75 ms more, once per workspace per process.** After that,
reads use the cached session.

![Median latency per endpoint: first read 230, 220 and 210 ms against later reads of 140, 150 and 140 ms](2026-11-11-scoped-storage-load-test/first-vs-later-read.svg)

The latency figure uses the skewed workload. "First read" means the first read
of a workspace by the load generator. That read may land on either Xylem pod, so some
reads labelled "later" were also a first read on the other pod. The +75 ms is a
fair estimate, not an exact one.

## What this means at scale

Projected rate: about *active workspaces × reading processes ÷ 48 min*.

| Active workspaces | Reading processes | Steady AssumeRole rate |
|---|---|---|
| 200 | 2 (this test) | 0.14/s |
| 1,000 | 50 | about 17/s |
| 5,000 | 50 | about 87/s |

These stay under STS's default per-account request quota (hundreds per second; check
Service Quotas for the account). A rolling deploy empties every process's cache, so
expect a burst like this test's warm-up minute after each deploy. There is one IAM
role for all workspaces, and DuckDB connections don't grow with workspace count.

## Not covered

- **Roots readers under load.** Roots reads passed `make integ` with the flag on but
  weren't part of this load test.
- **Session refresh at 48 minutes.** The run was shorter than one refresh cycle.
- **STS throttling behaviour.** The test never got near a quota, so retry and 503
  behaviour under throttling is untested.

## Re-running

```bash
LOADTEST_WORKSPACES=200 uv run locust \
    -f packages/tests/loadtest/scoped_storage_locustfile.py \
    --headless -u 40 -r 4 -t 10m --host <gateway URL> --csv <out>
```

On a review slot, set `COGNITO_DOMAIN` (SSM `/fangorn/<slot>/cognito/domain`) and
`COGNITO_TEST_CLIENTS` (secret `fangorn-test-client-secrets` in `fangorn-platform`),
and reach the gateway through `kubectl port-forward` to the Envoy service in
`fangorn-gateway`. Count STS calls afterwards with
`aws cloudtrail lookup-events --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRole`
in the slot's region, filtered to the `workspace-reader` role. Allow 5–15 minutes for
CloudTrail delivery.

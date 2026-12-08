---
name: diagnose
description: Diagnose integration test failures against the k3s cluster
---

Diagnose a local or cluster test failure.

## Failure context

$ARGUMENTS

## Environment detection

Detect where we're running and what cluster we're targeting:

!`kubectl config current-context 2>/dev/null || echo "NO_KUBE_CONTEXT"`
!`kubectl config current-context 2>/dev/null | grep -oP 'fangorn-\K[^/]+' || echo "unknown"`

The current kubectl context determines the target cluster. This could be:
- A local k3s cluster (`k3s-default`, `default`)
- A review environment (`arn:...fangorn-review3`)
- The integ environment (`arn:...fangorn-integ`)

Adapt endpoint URLs accordingly:
- **Local k3s**: services at `localhost:3000` via port-forward
- **Remote EKS**: services reachable via kubectl port-forward or in-cluster DNS

## Diagnosis procedure


### Step 1: Identify the failing service

Parse the test name and traceback to determine which service(s) are involved:
- `components/entmoot/` → Entmoot service
- `components/xylem/` → Xylem service
- `components/roots/` → Roots MCP servers
- `components/warden/` → Warden auth service
- `capabilities/` → Cross-service (check all involved services)
- `canary/` → Infrastructure-level issue

### Step 2: Check pod health

```bash
kubectl get pods -n fangorn-platform -o wide
kubectl get pods -n fangorn-mlops -o wide 2>/dev/null || true
```

Look for:
- Pods not in `Running` state
- High restart counts (>2)
- Pods that recently restarted (AGE column shows seconds/minutes)

### Step 3: Check for OOMKill or CrashLoop

```bash
kubectl get pods -n fangorn-platform -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.containerStatuses[0].state}{"\t"}{.status.containerStatuses[0].lastState}{"\n"}{end}'
```

### Step 4: Pull service logs

For the identified service(s):

```bash
kubectl logs deployment/<service> -n fangorn-platform --tail=100
```

Look for:
- Python tracebacks
- Connection refused errors
- Database errors
- Authentication failures
- Import errors (indicates bad code deployment)

### Step 5: Check recent code changes

```bash
git diff --stat HEAD~1
git diff HEAD~1 -- src/<relevant-package>/
```

See if recent changes correlate with the failure.

### Step 6: Check service registration (if tool/MCP related)

Adapt the gateway URL based on the detected environment:

```bash
# Determine gateway URL from context
GATEWAY=$(kubectl get svc -A -o jsonpath='{.items[?(@.spec.type=="LoadBalancer")].status.loadBalancer.ingress[0].hostname}' 2>/dev/null)
if [ -n "$GATEWAY" ]; then
  GATEWAY_URL="http://${GATEWAY}:3000"
else
  GATEWAY_URL="http://localhost:3000"
fi

curl -sf "${GATEWAY_URL}/xylem/health" || echo "Xylem unreachable at ${GATEWAY_URL}"
```

## Classification

Based on the diagnosis, classify as exactly ONE of:

### INFRA
Pod/cluster issue not caused by code changes.

Include:
- Which pod(s) are affected
- The specific error (OOMKilled, CrashLoopBackOff, ImagePullBackOff, scheduling failed)
- **Recommended action**: the exact remediation command(s)

Example actions:
```bash
kubectl delete pod <pod> -n fangorn-platform                    # evicted/stuck pod
kubectl rollout restart deployment/<name> -n fangorn-platform   # CrashLoop reset
kubectl delete pod --field-selector=status.phase==Failed -n fangorn-platform  # bulk clear
helm rollback fangorn -n fangorn-platform                       # bad deploy
```

### CODE
Application bug introduced by recent changes.

Include:
- The file and function causing the issue
- The relevant log line or traceback
- **Recommended action**: the specific fix (file, line, what to change)

### TEST
The test itself has an invalid assumption.

Include:
- What the test expects vs what actually happens
- Whether the test needs updating or the behavior is correct
- **Recommended action**: update the test assertion or fixture

### FLAKY
Transient failure (network timeout, race condition).

Include:
- Evidence it's transient (service is healthy, no code changes in that area, passes on mainline)
- **Recommended action**: retry (re-run pytest)

### CONFIG
Missing or wrong configuration.

Include:
- What config is wrong (env var, endpoint, secret, Helm value)
- **Recommended action**: where to fix it and what the value should be

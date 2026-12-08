---
name: preflight
description: Validate k3s cluster health before running integration tests
---

Check that the Fangorn k3s cluster is healthy and ready for integration tests.

## Checks

Run all of these and report results:

### 1. Pod status

```bash
kubectl get pods -n fangorn-platform --no-headers
kubectl get pods -n fangorn-auth --no-headers
```

Flag any pod NOT in `Running` status or with high restart counts (>3).

### 1b. Operator-managed data services

PostgreSQL, Valkey and Keycloak's database are operator CRs (the `fangorn-data`
and `fangorn-auth` releases), not Deployments — check their Ready condition:

```bash
kubectl get cluster fangorn-pg -n fangorn-platform -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' | grep -qx True || echo "FAIL: PostgreSQL Cluster fangorn-pg not Ready"
kubectl get valkeycluster fangorn-valkey -n fangorn-platform -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' | grep -qx True || echo "FAIL: ValkeyCluster fangorn-valkey not Ready"
kubectl get cluster fangorn-auth-pg -n fangorn-auth -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' | grep -qx True || echo "FAIL: Keycloak PostgreSQL Cluster fangorn-auth-pg not Ready"
```

### 2. Service endpoints

```bash
curl -sf --max-time 5 http://localhost:3000/xylem/health || echo "FAIL: Xylem gateway unreachable"
curl -sf --max-time 5 http://localhost:3000/warden/health || echo "FAIL: Warden unreachable"
curl -sf --max-time 5 http://localhost:3000/entmoot/health || echo "FAIL: Entmoot unreachable"
# Keycloak's health endpoints are on the management port (9000), which the
# fangorn-auth-keycloak alias Service does not expose; the realm's discovery
# document on 8080 proves both the server and the imported realm.
curl -sf --max-time 5 http://localhost:8080/realms/fangorn/.well-known/openid-configuration -o /dev/null || echo "FAIL: Keycloak unreachable"
kubectl get keycloak fangorn-auth-keycloak -n fangorn-auth -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' | grep -qx True || echo "FAIL: Keycloak CR not Ready"
kubectl get keycloakrealmimport fangorn -n fangorn-auth -o jsonpath='{.status.conditions[?(@.type=="Done")].status}' | grep -qx True || echo "FAIL: fangorn realm not imported"
```

### 3. Gateway status

```bash
kubectl get gateway -A
```

Gateway should be `PROGRAMMED`. If not, the Envoy controller may need attention.

### 4. Port-forwards

```bash
# Check if port-forwards are alive
curl -sf --max-time 2 http://localhost:3000/ -o /dev/null || echo "FAIL: Gateway port-forward down"
curl -sf --max-time 2 http://localhost:8080/realms/fangorn/.well-known/openid-configuration -o /dev/null || echo "FAIL: Keycloak port-forward down"
pg_isready -q -h localhost -p 5432 || echo "FAIL: PostgreSQL port-forward down"
```

## Output

Report a clear status summary:

- **READY**: All checks passed, safe to run integration tests.
- **DEGRADED**: Some services down. List which ones and the remediation command:
  - Pods unhealthy: `make dev-platform` or `kubectl delete pod <name> -n fangorn-platform`
  - PostgreSQL / Valkey CR not Ready: `make dev-infra` (operators: `deploy/cloudnative-pg`, `deploy/valkey-operator` in `fangorn-infrastructure` — if missing, `make infrastructure`)
  - Port-forwards dead: `make port-forward`
  - Gateway not programmed: `make dev-gateway`
  - Keycloak down: `make dev-auth` (Keycloak pods: `-l app=keycloak,app.kubernetes.io/instance=fangorn-auth-keycloak`; operator: `deploy/keycloak-operator` in `fangorn-auth` — if it is missing, `make infrastructure`)
- **DOWN**: Cluster not running. Run `make dev` to start everything.

Do NOT attempt to fix anything. Report only.

#!/usr/bin/env bash
# Stand up the synthetic WFS on the local k3s cluster and publish its layers.
#
#   packages/demos/synthetic-wfs/up.sh [DATA_DIR]
#
# DATA_DIR (default /tmp/synthetic-wfs) holds synthetic.gpkg; it is generated if
# missing. Idempotent: re-running re-publishes the layers. Tear down with
#   kubectl delete namespace fangorn-synthetic
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
export SYNTHETIC_DATA_DIR="${1:-/tmp/synthetic-wfs}"
NS=fangorn-synthetic
LOCAL_PORT="${SYNTHETIC_WFS_PORT:-18080}"
LAYERS=(points_5k points_50k polygons_dense_20k)

if [[ ! -f "$SYNTHETIC_DATA_DIR/synthetic.gpkg" ]]; then
  (cd "$REPO" && uv run python packages/demos/synthetic-wfs/generate.py --out "$SYNTHETIC_DATA_DIR")
fi

kubectl get namespace "$NS" >/dev/null 2>&1 || kubectl create namespace "$NS"
if ! kubectl get secret geoserver-admin -n "$NS" >/dev/null 2>&1; then
  kubectl create secret generic geoserver-admin -n "$NS" \
    --from-literal=password="$(openssl rand -hex 16)" >/dev/null
fi
envsubst '${SYNTHETIC_DATA_DIR}' < "$HERE/geoserver.yaml" | kubectl apply -f - >/dev/null
kubectl rollout status deploy/geoserver -n "$NS" --timeout=600s

PASSWORD="$(kubectl get secret geoserver-admin -n "$NS" -o jsonpath='{.data.password}' | base64 -d)"
kubectl port-forward -n "$NS" --address 127.0.0.1 svc/geoserver "$LOCAL_PORT:8080" >/dev/null 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT
REST="http://127.0.0.1:$LOCAL_PORT/geoserver/rest"
for _ in $(seq 1 30); do curl -sf -u "admin:$PASSWORD" "$REST/about/version.json" >/dev/null && break; sleep 1; done

rest() { curl -sf -u "admin:$PASSWORD" -H 'Content-Type: application/json' "$@"; }

rest -o /dev/null "$REST/workspaces/synthetic.json" \
  || rest -X POST "$REST/workspaces" -d '{"workspace":{"name":"synthetic"}}'
rest -o /dev/null "$REST/workspaces/synthetic/datastores/synthetic.json" \
  || rest -X POST "$REST/workspaces/synthetic/datastores" -d '{
    "dataStore": {"name": "synthetic", "connectionParameters": {"entry": [
      {"@key": "dbtype", "$": "geopkg"},
      {"@key": "database", "$": "file:///opt/synthetic/synthetic.gpkg"},
      {"@key": "read_only", "$": "true"}]}}}'
for layer in "${LAYERS[@]}"; do
  rest -o /dev/null "$REST/workspaces/synthetic/datastores/synthetic/featuretypes/$layer.json" \
    || rest -X POST "$REST/workspaces/synthetic/datastores/synthetic/featuretypes" \
         -d "{\"featureType\":{\"name\":\"$layer\",\"nativeName\":\"$layer\",\"srs\":\"EPSG:4326\"}}"
  echo "published synthetic:$layer"
done

echo "WFS (in-cluster): http://geoserver.$NS.svc.cluster.local:8080/geoserver/synthetic/wfs"

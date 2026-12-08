# shellcheck shell=bash
# Reach the Envoy gateway through the Kubernetes API instead of its load balancer.
#
# SOURCE this (`. gateway-tunnel.sh`); do not execute it. It starts a
# `kubectl port-forward` to the gateway Service on localhost:${GATEWAY_TUNNEL_PORT}
# (default 3000), waits until the gateway answers, and registers an EXIT trap
# that stops the forward when the sourcing shell exits.
#
# Why: CI runners sit outside the review VPCs. Reaching the gateway's load
# balancer means inbound internet traffic into the VPC, which VPC Block Public
# Access (`block-ingress`) drops. The EKS API endpoint is AWS-managed and
# outside the VPC, so a port-forward through it still works. This is the same
# path local development uses (scripts/port-forward.sh).
#
# The forward is restarted if it drops (for example when the Envoy pod it
# picked is rescheduled), so a long verify run survives a gateway rollout.
# Requests in flight at the moment of a drop fail; the suites' transport
# reruns (PYTEST_RERUN_ON) cover those.
#
# Requires: kubectl with a working kubeconfig, curl.

GATEWAY_TUNNEL_PORT="${GATEWAY_TUNNEL_PORT:-3000}"
GATEWAY_TUNNEL_NAMESPACE="${GATEWAY_TUNNEL_NAMESPACE:-fangorn-gateway}"
GATEWAY_TUNNEL_LOG="${GATEWAY_TUNNEL_LOG:-/tmp/gateway-tunnel.log}"
GATEWAY_TUNNEL_WAIT_SECONDS="${GATEWAY_TUNNEL_WAIT_SECONDS:-120}"

# Select the Envoy Service by its owning-gateway label, as discover-endpoint.sh
# does: its name carries a generated hash, and other Services in the cluster
# could match a looser selector.
_gateway_tunnel_svc="$(kubectl get svc -n "$GATEWAY_TUNNEL_NAMESPACE" \
    -l gateway.envoyproxy.io/owning-gateway-name=fangorn \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [[ -z "$_gateway_tunnel_svc" ]]; then
    echo "ERROR: gateway-tunnel: no Envoy gateway Service in ${GATEWAY_TUNNEL_NAMESPACE}" >&2
    return 1 2>/dev/null || exit 1
fi

_gateway_tunnel_pidfile="$(mktemp)"
(
    # The sourcing shell may run under `set -eo pipefail` (GitLab job scripts
    # do). This subshell inherits it, and a forward that exits non-zero (its
    # Envoy pod was replaced) would then end the LOOP instead of restarting it.
    set +e +o pipefail
    # A TERM while waiting ends the loop at once, so it cannot restart the
    # forward after _gateway_tunnel_stop has killed it.
    trap 'exit 0' TERM
    while :; do
        kubectl port-forward -n "$GATEWAY_TUNNEL_NAMESPACE" \
            "svc/${_gateway_tunnel_svc}" "${GATEWAY_TUNNEL_PORT}:3000" &
        echo $! >"$_gateway_tunnel_pidfile"
        wait $!
        echo "gateway-tunnel: port-forward exited ($?); restarting"
        sleep 1
    done
) >>"$GATEWAY_TUNNEL_LOG" 2>&1 </dev/null &
GATEWAY_TUNNEL_PID=$!
GATEWAY_TUNNEL_PIDFILE="$_gateway_tunnel_pidfile"
export GATEWAY_TUNNEL_PID GATEWAY_TUNNEL_PIDFILE

_gateway_tunnel_stop() {
    # The loop first, so it cannot start another forward; then its kubectl.
    kill "$GATEWAY_TUNNEL_PID" 2>/dev/null || true
    kill "$(cat "$GATEWAY_TUNNEL_PIDFILE" 2>/dev/null)" 2>/dev/null || true
    rm -f "$GATEWAY_TUNNEL_PIDFILE"
}
trap _gateway_tunnel_stop EXIT

# Ready = the gateway answers HTTP at all. Any status counts (a 404 or 401 from
# Envoy is an answer); 000 means no connection yet.
_gateway_tunnel_deadline=$((SECONDS + GATEWAY_TUNNEL_WAIT_SECONDS))
until [[ "$(curl -s -o /dev/null -m 5 -w '%{http_code}' \
    "http://localhost:${GATEWAY_TUNNEL_PORT}/" 2>/dev/null || true)" != "000" ]]; do
    if (( SECONDS >= _gateway_tunnel_deadline )); then
        echo "ERROR: gateway-tunnel: no answer on localhost:${GATEWAY_TUNNEL_PORT} after ${GATEWAY_TUNNEL_WAIT_SECONDS}s" >&2
        tail -n 20 "$GATEWAY_TUNNEL_LOG" >&2 || true
        return 1 2>/dev/null || exit 1
    fi
    sleep 2
done
echo "gateway-tunnel: svc/${_gateway_tunnel_svc} on localhost:${GATEWAY_TUNNEL_PORT}" >&2
unset _gateway_tunnel_svc _gateway_tunnel_deadline _gateway_tunnel_pidfile

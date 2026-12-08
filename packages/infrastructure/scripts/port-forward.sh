#!/bin/bash
# Port forwarding for local development services
#
# Forwards:
#   - Gateway (port 3000) — Envoy gateway for UI + all API routes
#   - Keycloak (port 8080) — authentication
#   - PostgreSQL (port 5432) — direct debugging access
#
# The k3s ServiceLB sometimes binds to a Docker bridge IP (240.x.x.x)
# that is not reachable from localhost. These explicit port-forwards
# ensure localhost always works regardless of ServiceLB behaviour.
#
# Usage: ./scripts/port-forward.sh [start|stop|status]

set -e

NS_PLATFORM="fangorn-platform"
NS_GATEWAY="fangorn-gateway"
NS_AUTH="fangorn-auth"

start_forwards() {
    # Forwarding exposes the cluster on localhost, where the register and
    # policy scripts write to it, so only a local k3s is forwarded.
    bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/require-local-k3s.sh" || exit 1
    pkill -f "kubectl port-forward.*fangorn" 2>/dev/null || true
    sleep 1

    # Launch port-forwards in a new session (setsid) so they survive
    # the parent shell/terminal exiting. Without setsid, processes
    # launched from agent shells die when the chat session ends.

    # Gateway (UI + all service routes)
    setsid kubectl port-forward -n $NS_GATEWAY svc/envoy-fangorn-gateway-fangorn-e6cbe3cb 3000:3000 --address 127.0.0.1 < /dev/null > /dev/null 2>&1 &

    setsid kubectl port-forward -n $NS_AUTH svc/fangorn-auth-keycloak 8080:8080 --address 127.0.0.1 < /dev/null > /dev/null 2>&1 &

    setsid kubectl port-forward -n $NS_PLATFORM svc/fangorn-data-postgresql 5432:5432 --address 127.0.0.1 < /dev/null > /dev/null 2>&1 &

    sleep 2
    echo "Port forwarding started"
    echo "  localhost:3000 → Gateway (UI + APIs)"
    echo "  localhost:8080 → Keycloak (auth)"
    echo "  localhost:5432 → PostgreSQL"
    status_forwards
}

stop_forwards() {
    pkill -f "kubectl port-forward.*fangorn" 2>/dev/null || true
    echo "Port forwarding stopped"
}

status_forwards() {
    echo ""
    echo "Running port-forwards:"
    pgrep -af "kubectl port-forward" 2>/dev/null || echo "  (none)"
}

case "${1:-start}" in
    start)  start_forwards ;;
    stop)   stop_forwards ;;
    status) status_forwards ;;
    *)      echo "Usage: $0 [start|stop|status]" ;;
esac

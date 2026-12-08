"""Gateway proxy overhead measurement — direct MCP vs gateway REST.

Measures the latency the Xylem gateway adds on top of raw roots server
execution. Each user fires the SAME tool call via both paths and Locust
records them as separate request types for side-by-side percentile comparison.

User classes:
  AnalyticsOverhead  — RunSQLQuery: local S3 read (CPU-bound DuckDB)

The `direct` tasks call `/roots/<server>/mcp` on the gateway, which exists only
when the gateway chart sets `roots.exposeDirectRoutes=true` (off everywhere by
default: a direct route skips Xylem's dataset resolution). Without it the
`direct` tasks fail; `--tags gateway` runs the gateway path alone.

Run:
    # Web UI (http://localhost:8089)
    uv run locust -f packages/tests/loadtest/gateway_overhead_locustfile.py

    # Headless — 2 users, 90s
    uv run locust -f packages/tests/loadtest/gateway_overhead_locustfile.py \
        --headless -u 2 -r 1 -t 90s --host http://localhost:3000

    # Analytics only (isolates DuckDB overhead)
    uv run locust -f packages/tests/loadtest/gateway_overhead_locustfile.py \
        --headless -u 2 -r 1 -t 90s --host http://localhost:3000 \
        --tags analytics
"""

from __future__ import annotations

import logging
import os
import sys
import time
import uuid

import requests
from locust import HttpUser, between, events, tag, task

sys.path.insert(0, os.path.dirname(__file__))
from auth import get_auth_context
from seed import XYLEM_API

logger = logging.getLogger(__name__)

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")

_shared_state: dict = {}


def _mcp_invoke(
    host: str, mcp_path: str, headers: dict, tool_name: str, arguments: dict
) -> requests.Response:
    """Raw streamable-HTTP MCP tool call in 3 POSTs (init, notify, call)."""
    url = f"{host}{mcp_path}"
    h = {
        **headers,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    # 1. Initialize
    init = requests.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "locust", "version": "1.0"},
            },
        },
        headers=h,
        timeout=30,
    )
    sid = init.headers.get("mcp-session-id", "")
    if sid:
        h["mcp-session-id"] = sid

    # 2. Notify initialized
    requests.post(
        url,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=h,
        timeout=10,
    )

    # 3. Call tool
    call_id = uuid.uuid4().hex[:8]
    return requests.post(
        url,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
                "_meta": {
                    "client": {
                        "tool_call": {
                            "tool_call_id": call_id,
                            "tool_name": f"locust.{tool_name}",
                            "execution_id": f"locust-{call_id}",
                            "workspace_id": "test",
                        }
                    }
                },
            },
        },
        headers=h,
        timeout=90,
    )


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    """Authenticate and seed a small dataset."""
    host = environment.host or GATEWAY_URL
    try:
        token, workspace_id, headers = get_auth_context(host)

        dataset_id = f"overhead-{uuid.uuid4().hex[:8]}"
        rows = [{"id": i, "x": i * 2, "y": i * 3, "value": float(i)} for i in range(50)]
        requests.post(
            f"{host}{XYLEM_API}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "overhead-test",
                "title": "Overhead",
                "data": rows,
            },
            headers=headers,
            timeout=30,
        ).raise_for_status()

        meta = requests.get(
            f"{host}{XYLEM_API}/datasets/{dataset_id}", headers=headers, timeout=10
        ).json()

        _shared_state.update({
            "headers": headers,
            "host": host,
            "workspace_id": workspace_id,
            "dataset_id": dataset_id,
            "location": meta.get("location", ""),
            "table_name": meta.get("table_name", "overhead"),
            "ready": True,
        })
        logger.info(f"Setup OK: ws={workspace_id} ds={dataset_id}")
    except Exception:
        logger.exception("Setup failed")
        _shared_state["ready"] = False


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    host = _shared_state.get("host", "")
    headers = _shared_state.get("headers", {})
    ds = _shared_state.get("dataset_id")
    if ds:
        requests.delete(f"{host}{XYLEM_API}/datasets/{ds}", headers=headers, timeout=10)


class AnalyticsOverhead(HttpUser):
    """RunSQLQuery — compares direct roots-platform-analytics MCP vs gateway REST."""

    weight = 3
    wait_time = between(1.0, 3.0)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])
        self._host = _shared_state["host"]
        self._ws = _shared_state["workspace_id"]
        self._args = {
            "datasets": [
                {
                    "id": _shared_state["dataset_id"],
                    "workspace_id": self._ws,
                    "title": "Overhead",
                    "table_name": _shared_state["table_name"],
                    "location": _shared_state["location"],
                    "structure": "structured",
                    "mime_type": "application/vnd.apache.parquet",
                }
            ],
            "sql_query": f'SELECT * FROM "{_shared_state["table_name"]}" LIMIT 10',
        }

    @tag("analytics", "direct")
    @task(1)
    def direct_analytics(self):
        start = time.perf_counter()
        exc = None
        try:
            resp = _mcp_invoke(
                self._host,
                "/roots/analytics/mcp",
                _shared_state["headers"],
                "RunSQLQuery",
                self._args,
            )
            if resp.status_code != 200:
                exc = Exception(f"MCP {resp.status_code}")
        except Exception as e:
            exc = e
        self.environment.events.request.fire(
            request_type="MCP",
            name="[direct] analytics/RunSQLQuery",
            response_time=(time.perf_counter() - start) * 1000,
            response_length=0,
            exception=exc,
            context={},
        )

    @tag("analytics", "gateway")
    @task(1)
    def gateway_analytics(self):
        with self.client.post(
            f"{XYLEM_API}/gateway/tools/roots-platform-analytics/RunSQLQuery/invoke",
            json={
                "arguments": self._args,
                "tool_call_meta": {
                    "execution_id": f"locust-{uuid.uuid4().hex[:8]}",
                    "workspace_id": self._ws,
                    "tool_call_id": str(uuid.uuid4()),
                    "tool_name": "roots-platform-analytics_RunSQLQuery",
                },
            },
            name="[gateway] analytics/RunSQLQuery",
            catch_response=True,
            timeout=90,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"{resp.status_code}: {resp.text[:100]}")

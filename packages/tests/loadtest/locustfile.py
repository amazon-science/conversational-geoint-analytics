"""Xylem load test — models real agent query patterns.

An Entmoot agent session hitting Xylem looks like:

  1. ListWorkspaceDatasets — fires get_streaming_schemas() which runs
     up to 5 concurrent DuckDB DESCRIBE queries (semaphore-bounded)
  2. GetDatasetSchema × N — each fires a DuckDB DESCRIBE per dataset
  3. Tool invocations (5 concurrent) — each resolves
     dataset args via Postgres, then invokes roots servers. The roots
     servers (analytics especially) fire DuckDB SELECT queries.
  4. REST reads — UI or downstream consumers hit /data and /schema
     endpoints, each consuming a DuckDB pool slot.

With pool_size=2 and queue_wait=60s, even ONE agent session can exhaust
the pool during schema introspection. Two concurrent agents guarantee
queueing. This test models that.

User classes:
  AgentSession   — Models a full agent turn: list → schemas → queries
  AgentBurst     — Models agent fan-out: 5-10 concurrent DuckDB queries
  MetadataUser   — Baseline: metadata-only ops (no DuckDB)

Run:
    # Web UI (http://localhost:8089)
    uv run locust -f packages/tests/loadtest/locustfile.py

    # Headless — 3 concurrent agents, 2 min (models real multi-user load)
    uv run locust -f packages/tests/loadtest/locustfile.py \\
        --headless -u 3 -r 1 -t 2m --host http://localhost:3000

    # Burst-only stress test (max pool pressure)
    uv run locust -f packages/tests/loadtest/locustfile.py \\
        --headless -u 5 -r 2 -t 2m --host http://localhost:3000 \\
        --tags burst

    # Full agent sessions + background UI traffic
    uv run locust -f packages/tests/loadtest/locustfile.py \\
        --headless -u 6 -r 1 -t 3m --host http://localhost:3000
"""

from __future__ import annotations

import logging
import os
import random
import sys

from gevent.pool import Group
from locust import HttpUser, between, events, tag, task

sys.path.insert(0, os.path.dirname(__file__))
from auth import get_auth_context
from seed import cleanup_datasets, seed_datasets

logger = logging.getLogger(__name__)

XYLEM_API = "/xylem/api/v1"

_shared_state: dict = {}


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    """Authenticate and seed datasets once before any users spawn."""
    host = environment.host or os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
    seed_count = int(os.getenv("LOADTEST_SEED_DATASETS", "8"))

    try:
        logger.info(f"Authenticating against {host}...")
        token, workspace_id, headers = get_auth_context(host)
        logger.info(f"Workspace: {workspace_id}")

        logger.info(f"Seeding {seed_count} datasets...")
        seeds = seed_datasets(host, headers, count=seed_count)
        logger.info(f"Seeded {len(seeds)} datasets: {[s['id'] for s in seeds]}")

        _shared_state["headers"] = headers
        _shared_state["seeds"] = seeds
        _shared_state["host"] = host
        _shared_state["ready"] = True
    except Exception:
        logger.exception("Setup failed — users will not run")
        _shared_state["ready"] = False


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    """Clean up seeded datasets."""
    host = _shared_state.get("host", "")
    headers = _shared_state.get("headers", {})
    seeds = _shared_state.get("seeds", [])
    if seeds:
        logger.info(f"Cleaning up {len(seeds)} datasets...")
        cleanup_datasets(host, headers, seeds)


def _pick_dataset() -> dict:
    return random.choice(_shared_state["seeds"])


def _pick_datasets(n: int) -> list[dict]:
    seeds = _shared_state["seeds"]
    return random.sample(seeds, min(n, len(seeds)))


class AgentSession(HttpUser):
    """Models a full Entmoot agent turn against Xylem.

    Sequence per turn:
      1. ListWorkspaceDatasets (triggers get_streaming_schemas → 5 concurrent DESCRIBE)
      2. GetDatasetSchema × 3-5 datasets (sequential, each a DuckDB DESCRIBE)
      3. Data reads × 2-4 (simulates roots-platform-analytics RunSQLQuery results being
         fetched back, or agent reading results via REST)

    This is the realistic agent workload. Steps 2-3 may partially
    overlap, and the sequential version still stresses the pool because
    each step holds a connection for ~50-100ms.
    """

    weight = 3
    wait_time = between(2.0, 5.0)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("agent", "session")
    @task(3)
    def full_agent_turn(self):
        """Simulate a complete agent turn: list → schema × N → data × N."""
        # Step 1: ListWorkspaceDatasets (server-side fires get_streaming_schemas)
        self.client.get(
            f"{XYLEM_API}/datasets",
            params={"limit": 50},
            name="[agent] 1-list-datasets",
        )

        # Step 2: GetDatasetSchema for 3-5 datasets (sequential, like Simple executor)
        schema_count = random.randint(3, 5)
        targets = _pick_datasets(schema_count)
        for ds in targets:
            self.client.get(
                f"{XYLEM_API}/datasets/{ds['id']}/schema",
                name="[agent] 2-get-schema",
            )

        # Step 3: Data reads (agent fetching query results)
        read_count = random.randint(2, 4)
        for _ in range(read_count):
            ds = _pick_dataset()
            self.client.get(
                f"{XYLEM_API}/datasets/{ds['id']}/data",
                params={"limit": min(ds["rows"], 5000)},
                name="[agent] 3-read-data",
            )

    @tag("agent", "session")
    @task(1)
    def schema_heavy_turn(self):
        """Agent inspecting many datasets before deciding what to query."""
        self.client.get(
            f"{XYLEM_API}/datasets",
            params={"limit": 50},
            name="[agent] 1-list-datasets",
        )

        # Inspect all available datasets
        for ds in _shared_state["seeds"]:
            self.client.get(
                f"{XYLEM_API}/datasets/{ds['id']}/schema",
                name="[agent] 2-get-schema (full sweep)",
            )


class AgentBurst(HttpUser):
    """Models agent executor fan-out — concurrent DuckDB queries.

    The executor fires up to 5 tool calls in parallel (semaphore-bounded).
    Each tool call that reads data hits DuckDB. This user simulates
    that burst pattern using gevent greenlets to fire requests
    concurrently from a single user, which is what actually happens
    when the agent executor runs.

    This is the primary pool exhaustion vector: 5-10 concurrent
    requests from ONE agent session competing for pool_size=2.
    """

    weight = 2
    wait_time = between(3.0, 8.0)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("burst", "duckdb")
    @task(3)
    def agent_fan_out_5(self):
        """5 concurrent schema+data queries — models executor with 5 parallel tools."""
        targets = _pick_datasets(5)
        group = Group()
        for ds in targets:
            group.spawn(self._schema_then_data, ds)
        group.join()

    @tag("burst", "duckdb")
    @task(2)
    def agent_fan_out_10(self):
        """10 concurrent queries — models executor at max with schema introspection."""
        targets = _pick_datasets(8)
        group = Group()
        # 5 schema lookups + 5 data reads, all concurrent
        for ds in targets[:5]:
            group.spawn(self._schema_query, ds)
        for ds in targets[3:]:
            group.spawn(self._data_query, ds)
        group.join()

    @tag("burst", "duckdb")
    @task(1)
    def streaming_schema_burst(self):
        """Simulates get_streaming_schemas: N concurrent DESCRIBE queries.

        This mirrors what happens server-side during ListWorkspaceDatasets
        when there are streaming datasets — fires DESCRIBE concurrently
        with a semaphore of 5. We fire them from the client side to
        stack on top of any server-side concurrency.
        """
        group = Group()
        for ds in _shared_state["seeds"]:
            group.spawn(self._schema_query, ds)
        group.join()

    def _schema_then_data(self, ds: dict):
        """Single tool pattern: resolve schema, then read data."""
        self.client.get(
            f"{XYLEM_API}/datasets/{ds['id']}/schema",
            name="[burst] schema",
        )
        self.client.get(
            f"{XYLEM_API}/datasets/{ds['id']}/data",
            params={"limit": min(ds["rows"], 5000)},
            name="[burst] data",
        )

    def _schema_query(self, ds: dict):
        self.client.get(
            f"{XYLEM_API}/datasets/{ds['id']}/schema",
            name="[burst] schema",
        )

    def _data_query(self, ds: dict):
        self.client.get(
            f"{XYLEM_API}/datasets/{ds['id']}/data",
            params={"limit": min(ds["rows"], 8000)},
            name="[burst] data",
        )


class MetadataUser(HttpUser):
    """Metadata-only endpoints — PostgreSQL baseline, no DuckDB.

    These should remain fast regardless of DuckDB pool pressure.
    If list/search latency degrades under load, the bottleneck is
    upstream (Envoy, FastAPI, or PostgreSQL) rather than DuckDB.
    """

    weight = 1
    wait_time = between(1.0, 3.0)

    def on_start(self):
        if not _shared_state.get("ready"):
            raise StopIteration("Setup failed")
        self.client.headers.update(_shared_state["headers"])

    @tag("metadata")
    @task(3)
    def list_datasets(self):
        self.client.get(
            f"{XYLEM_API}/datasets",
            params={"limit": 50},
            name="[meta] list",
        )

    @tag("metadata")
    @task(2)
    def search_datasets(self):
        query = random.choice(["load", "test", "fixture", "data", "sensor"])
        self.client.get(
            f"{XYLEM_API}/datasets/search",
            params={"query": query, "limit": 20},
            name="[meta] search",
        )

    @tag("metadata")
    @task(1)
    def health_check(self):
        self.client.get("/xylem/health", name="[meta] health")

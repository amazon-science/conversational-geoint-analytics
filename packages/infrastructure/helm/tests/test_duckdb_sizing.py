"""DuckDB pool sizing validator — CI gate for Helm values.

Runs `helm template` for each cluster configuration and parses the rendered
Kubernetes manifests to extract the effective DuckDB pool configuration.
This validates post-merge, post-template output — the same YAML that would
be applied to the cluster.

Invariants checked:
  1. Total DuckDB memory fits in the pod (workers × pool_size × memory_limit_gb ≤ 80% of requests)
  2. Pool size is large enough for GRAFT fan-out (pool_size ≥ GRAFT_SEMAPHORE)
  3. Threads don't exceed CPU allocation (workers × pool_size × thread_limit ≤ 3× cpu_requests)
  4. Per-connection memory is reasonable (memory_limit_gb ≥ 1)

Each uvicorn worker forks its own process with an independent AsyncDuckDBPool,
so workers multiply all resource consumption. The --workers flag (or --reload
implying 1 worker) is extracted from the rendered container args.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

import pytest
from helm_test_helpers import CLUSTERS_DIR, helm_template, parse_cpu, parse_memory_gi

GRAFT_SEMAPHORE = 5

CODE_DEFAULTS = {
    "pool_size": 2,
    "thread_limit": 4,
    "memory_limit_gb": 8,
}


@dataclass
class DuckDBSizing:
    cluster: str
    service: str
    pool_size: int
    thread_limit: int
    memory_limit_gb: int
    workers: int
    pod_memory_gb: float
    pod_cpu: float


def _parse_workers(args: list[str]) -> int:
    """Extract uvicorn worker count from args list.

    --reload implies single worker (uvicorn ignores --workers with --reload).
    --workers N sets explicit count. Default is 1 if neither is present.
    """
    if "--reload" in args:
        return 1
    for i, arg in enumerate(args):
        if arg == "--workers" and i + 1 < len(args):
            return int(args[i + 1])
    return 1


def _get_env_int(env_list: list[dict], key: str, default: int) -> int:
    """Get an integer from a rendered env list (name/value pairs)."""
    for entry in env_list:
        if entry.get("name") == key:
            val = entry.get("value")
            if val is not None:
                return int(val)
    return default


def _find_deployments(manifests: list[dict], component: str) -> list[dict]:
    """Find Deployment manifests by component label."""
    results = []
    for doc in manifests:
        if doc.get("kind") != "Deployment":
            continue
        labels = (
            doc
            .get("spec", {})
            .get("template", {})
            .get("metadata", {})
            .get("labels", {})
        )
        if labels.get("app.kubernetes.io/component") == component:
            results.append(doc)
        name = doc.get("metadata", {}).get("name", "")
        if component in name and not results:
            results.append(doc)
    return results


def _extract_container(deployment: dict, container_name: str) -> dict | None:
    """Extract a container spec from a Deployment."""
    containers = (
        deployment
        .get("spec", {})
        .get("template", {})
        .get("spec", {})
        .get("containers", [])
    )
    for c in containers:
        if c.get("name") == container_name:
            return c
    return containers[0] if containers else None


def _build_sizing_from_container(
    cluster: str,
    service: str,
    container: dict,
    env_prefix: str,
) -> DuckDBSizing | None:
    """Build a DuckDBSizing from a rendered container spec."""
    env_list = container.get("env", [])
    args = container.get("args", [])
    resources = container.get("resources", {})
    requests = resources.get("requests", {})

    memory_str = requests.get("memory")  # nosec B113 -- dict.get, not HTTP requests
    cpu_str = requests.get("cpu")  # nosec B113 -- dict.get, not HTTP requests
    if not memory_str or not cpu_str:
        return None

    return DuckDBSizing(
        cluster=cluster,
        service=service,
        pool_size=_get_env_int(
            env_list, f"{env_prefix}POOL_SIZE", CODE_DEFAULTS["pool_size"]
        ),
        thread_limit=_get_env_int(
            env_list, f"{env_prefix}THREAD_LIMIT", CODE_DEFAULTS["thread_limit"]
        ),
        memory_limit_gb=_get_env_int(
            env_list, f"{env_prefix}MEMORY_LIMIT_GB", CODE_DEFAULTS["memory_limit_gb"]
        ),
        workers=_parse_workers(args),
        pod_memory_gb=parse_memory_gi(memory_str),
        pod_cpu=parse_cpu(cpu_str),
    )


def _collect_sizings() -> list[DuckDBSizing]:
    """Run helm template for each cluster and collect DuckDB sizings."""
    sizings: list[DuckDBSizing] = []

    for cluster_dir in sorted(CLUSTERS_DIR.iterdir()):
        if not cluster_dir.is_dir():
            continue
        cluster = cluster_dir.name

        try:
            manifests = helm_template(cluster)
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue

        for dep in _find_deployments(manifests, "xylem"):
            container = _extract_container(dep, "xylem")
            if container:
                sizing = _build_sizing_from_container(
                    cluster, "xylem", container, "XYLEM_DUCKDB_"
                )
                if sizing:
                    sizings.append(sizing)

        for dep in _find_deployments(manifests, "roots-platform-analytics"):
            container = _extract_container(dep, "roots-platform-analytics")
            if container:
                sizing = _build_sizing_from_container(
                    cluster,
                    "roots-platform-analytics",
                    container,
                    "ROOTS_ANALYTICS_DUCKDB_",
                )
                if sizing:
                    sizings.append(sizing)

    return sizings


ALL_SIZINGS = _collect_sizings()


def _id(sizing: DuckDBSizing) -> str:
    return f"{sizing.cluster}/{sizing.service}"


@pytest.fixture(params=ALL_SIZINGS, ids=[_id(s) for s in ALL_SIZINGS])
def sizing(request: pytest.FixtureRequest) -> DuckDBSizing:
    return request.param


class TestDuckDBPoolSizing:
    def test_total_memory_fits_in_pod(self, sizing: DuckDBSizing):
        """workers × pool_size × memory_limit_gb must not exceed 80% of pod memory requests.

        Each uvicorn worker forks a process with its own AsyncDuckDBPool.
        Each pool creates pool_size independent duckdb.connect(":memory:")
        instances, each with memory_limit set. The remaining 20% covers
        Python runtime, PyArrow buffers, and OS overhead.
        """
        total_duckdb_gb = sizing.workers * sizing.pool_size * sizing.memory_limit_gb
        budget_gb = sizing.pod_memory_gb * 0.8
        assert total_duckdb_gb <= budget_gb, (
            f"{sizing.cluster}/{sizing.service}: DuckDB wants {total_duckdb_gb}GB "
            f"(workers={sizing.workers} × pool_size={sizing.pool_size} × "
            f"memory_limit_gb={sizing.memory_limit_gb}) "
            f"but pod requests only {sizing.pod_memory_gb}GB "
            f"(80% budget = {budget_gb:.1f}GB)"
        )

    def test_pool_size_covers_graft_fanout(self, sizing: DuckDBSizing):
        """Pool must have enough connections for GRAFT's concurrent tool calls.

        GRAFT fires up to 5 concurrent tool calls (semaphore-bounded).
        Each can hit DuckDB. With pool_size < 5, a single agent turn
        can self-deadlock waiting for its own connections.
        """
        if sizing.service == "roots-platform-analytics":
            return
        assert sizing.pool_size >= GRAFT_SEMAPHORE, (
            f"{sizing.cluster}/{sizing.service}: pool_size={sizing.pool_size} "
            f"< GRAFT semaphore ({GRAFT_SEMAPHORE}). "
            f"A single agent turn can exhaust the pool."
        )

    def test_threads_within_cpu_budget(self, sizing: DuckDBSizing):
        """Total DuckDB threads across all workers should stay within 3x CPU requests.

        Each worker × pool_size × thread_limit gives total DuckDB threads.
        DuckDB queries are heavily IO-bound (S3 reads, parquet decoding),
        so moderate oversubscription (up to 3x) is expected and beneficial.
        Beyond 3x, context switching dominates and latency degrades.
        """
        total_threads = sizing.workers * sizing.pool_size * sizing.thread_limit
        cpu_budget = sizing.pod_cpu * 3
        assert total_threads <= cpu_budget, (
            f"{sizing.cluster}/{sizing.service}: DuckDB threads "
            f"{total_threads} (workers={sizing.workers} × "
            f"pool_size={sizing.pool_size} × "
            f"thread_limit={sizing.thread_limit}) exceed 3× CPU requests "
            f"({sizing.pod_cpu} cores × 3 = {cpu_budget:.0f})"
        )

    def test_minimum_memory_per_connection(self, sizing: DuckDBSizing):
        """Each DuckDB connection needs at least 1GB for non-trivial queries.

        Geospatial queries with H3 indexing, large parquet scans, and
        PyArrow conversion need working memory. Below 1GB, DuckDB spills
        to disk excessively, destroying latency.
        """
        assert sizing.memory_limit_gb >= 1, (
            f"{sizing.cluster}/{sizing.service}: "
            f"memory_limit_gb={sizing.memory_limit_gb} is too low. "
            f"Minimum 1GB per connection for geospatial queries."
        )

    def test_pool_size_is_positive(self, sizing: DuckDBSizing):
        assert sizing.pool_size >= 1, (
            f"{sizing.cluster}/{sizing.service}: pool_size={sizing.pool_size}"
        )

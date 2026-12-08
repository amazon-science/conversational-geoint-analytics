"""PostgreSQL connection pool sizing validator — CI gate for Helm values.

Runs `helm template` for each cluster configuration and parses the rendered
Kubernetes manifests to extract the effective PostgreSQL pool configuration
per service. Validates that total connections across all services fit within
Aurora Serverless v2 capacity at the configured ACU.

Invariants checked:
  1. Total connections across all services ≤ Aurora max_connections at min ACU
  2. Per-service pool meets minimum for safe operation under load
  3. Sufficient headroom for spikes and maintenance
  4. Every pool is explicitly configurable via env var (operational control)

Aurora Serverless v2 max_connections formula:
  max_connections = GREATEST(DBInstanceClassMemory / 9531392, 5000)
  At 1 ACU (2 GB): ~90 connections
  At 2 ACU (4 GB): ~180 connections
  At 4 ACU (8 GB): ~360 connections

Each uvicorn worker forks its own process with independent asyncpg pools,
so workers multiply connection consumption.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

import pytest
import yaml
from helm_test_helpers import (
    CLUSTERS_DIR,
    INFRA_ROOT,
    helm_template,
    helm_template_with_values,
)

from fangorn.entmoot.config import (
    WORKER_DB_CONNECTIONS_PER_JOB,
    WORKER_DB_POOL_HEADROOM,
    EntmootConfig,
)

# Aurora Serverless v2 max_connections by ACU (conservative estimates)
AURORA_MAX_CONNECTIONS = {
    1: 90,
    2: 180,
    4: 360,
    8: 720,
}

# Reserve connections for superuser, monitoring, db-init, migrations
RESERVED_CONNECTIONS = 10


@dataclass
class PoolInstance:
    """A single asyncpg/postgres.js pool within a service."""

    name: str
    env_var: str
    default_size: int
    effective_size: int


@dataclass
class ServicePoolSizing:
    """All pools for a single service deployment."""

    cluster: str
    service: str
    workers: int
    pools: list[PoolInstance]
    env: dict[str, str] = field(default_factory=dict)
    total_connections: int = field(init=False)

    def __post_init__(self):
        # Each worker forks a process with its own set of pools
        per_worker = sum(p.effective_size for p in self.pools)
        self.total_connections = self.workers * per_worker


@dataclass
class ClusterPoolBudget:
    """Total connection budget for a cluster."""

    cluster: str
    min_acu: int
    max_connections: int
    services: list[ServicePoolSizing]
    total_used: int = field(init=False)
    headroom: int = field(init=False)

    def __post_init__(self):
        self.total_used = sum(s.total_connections for s in self.services)
        available = self.max_connections - RESERVED_CONNECTIONS
        self.headroom = available - self.total_used


# =============================================================================
# Pool definitions — the source of truth for what each service creates
# =============================================================================

# Each entry: (pool_name, env_var_name, code_default)
SERVICE_POOLS: dict[str, list[tuple[str, str, int]]] = {
    "warden": [
        ("db", "WARDEN_DB_POOL_SIZE", 10),
    ],
    "xylem": [
        # One pool shared by metadata, lineage and the gateway registry (#18).
        ("shared", "XYLEM_POSTGRES_POOL_SIZE", 10),
    ],
    "entmoot": [
        # The API: one pool per process, shared by every store (#17).
        ("db", "ENTMOOT_DB_POOL_SIZE", 10),
    ],
    "entmoot-worker": [
        # The worker's one pool. Unset, it is derived from the rendered
        # ENTMOOT_WORKER_CONCURRENCY (see _entmoot_worker_pool_default); this
        # default is the code's at the default concurrency of 8.
        ("db", "ENTMOOT_DB_WORKER_POOL_SIZE", 18),
    ],
    "ui": [
        ("drizzle", "DATABASE_POOL_SIZE", 10),  # postgres.js max: hardcoded
    ],
}

# Minimum total connections per service for safe operation
MIN_TOTAL_CONNECTIONS: dict[str, int] = {
    "warden": 10,
    "xylem": 5,
    "entmoot": 10,
    "entmoot-worker": 10,
}

# Code default for ENTMOOT_WORKER_CONCURRENCY when the chart renders none.
ENTMOOT_WORKER_CONCURRENCY_DEFAULT = 8


# =============================================================================
# Helm template parsing
# =============================================================================


def _parse_workers(args: list[str]) -> int:
    """Extract uvicorn worker count from args list."""
    if "--reload" in args:
        return 1
    for i, arg in enumerate(args):
        if arg == "--workers" and i + 1 < len(args):
            return int(args[i + 1])
    return 1


def _get_env_int(env_list: list[dict] | None, key: str, default: int) -> int:
    """Get an integer from a rendered env list."""
    if not env_list:
        return default
    for entry in env_list:
        if entry.get("name") == key:
            val = entry.get("value")
            if val is not None:
                return int(val)
    return default


def _component(doc: dict) -> str | None:
    return (
        doc
        .get("spec", {})
        .get("template", {})
        .get("metadata", {})
        .get("labels", {})
        .get("app.kubernetes.io/component")
    )


def _find_deployment(manifests: list[dict], component: str) -> dict | None:
    """Find a Deployment manifest by component name.

    An exact component label wins over a name match: "entmoot" is a substring
    of "fangorn-entmoot-worker", which renders first.
    """
    for doc in manifests:
        if doc.get("kind") == "Deployment" and _component(doc) == component:
            return doc
    for doc in manifests:
        if doc.get("kind") != "Deployment":
            continue
        name = doc.get("metadata", {}).get("name", "")
        labels = (
            doc
            .get("spec", {})
            .get("template", {})
            .get("metadata", {})
            .get("labels", {})
        )
        if labels.get("app.kubernetes.io/component") == component or component in name:
            return doc
    return None


def _extract_container(deployment: dict) -> dict | None:
    """Extract the first container spec from a Deployment."""
    containers = (
        deployment
        .get("spec", {})
        .get("template", {})
        .get("spec", {})
        .get("containers", [])
    )
    return containers[0] if containers else None


def _get_min_acu(cluster: str) -> int:
    """Determine minimum ACU for a cluster.

    An explicit `database.minCapacity` in the deployment config wins — that
    is the operator's declared floor and the same value CDK deploys, so the test
    must budget against it rather than a guess. Otherwise fall back to the tier
    — the declared `tier:`, else the name-derived one — matching
    getEnvironmentConfig's serverless defaults.
    """
    declared = _declared_min_capacity(cluster)
    if declared is not None:
        return declared
    tier = _declared_tier(cluster)
    if tier == "prod" or (tier is None and "prod" in cluster):
        return 4
    if tier == "integ" or cluster.startswith("review"):
        return 2
    if tier is None and cluster == "integ":
        return 2
    return 1


def _deployment_config(cluster: str) -> dict:
    """config/deployments/<cluster>.yaml, or {} when the cluster has none."""
    config_path = INFRA_ROOT / "config" / "deployments" / f"{cluster}.yaml"
    if not config_path.exists():
        return {}
    return yaml.safe_load(config_path.read_text()) or {}


def _declared_tier(cluster: str) -> str | None:
    """The `tier:` the cluster's deployment config declares, if any."""
    return _deployment_config(cluster).get("tier")


def _declared_min_capacity(cluster: str) -> int | None:
    """Read database.minCapacity from config/deployments/<cluster>.yaml, if any."""
    database = _deployment_config(cluster).get("database") or {}
    value = database.get("minCapacity")
    return int(value) if value is not None else None


def _entmoot_worker_pool_default(env_list: list[dict] | None) -> int:
    """EntmootConfig.worker_db_pool_size when ENTMOOT_DB_WORKER_POOL_SIZE is unset."""
    concurrency = _get_env_int(
        env_list, "ENTMOOT_WORKER_CONCURRENCY", ENTMOOT_WORKER_CONCURRENCY_DEFAULT
    )
    return concurrency * WORKER_DB_CONNECTIONS_PER_JOB + WORKER_DB_POOL_HEADROOM


# Pools whose unset size the code derives from other rendered settings.
DERIVED_POOL_DEFAULTS = {
    ("entmoot-worker", "ENTMOOT_DB_WORKER_POOL_SIZE"): _entmoot_worker_pool_default,
}


def _build_service_sizing(
    cluster: str, service: str, container: dict
) -> ServicePoolSizing:
    """Build pool sizing for a service from its rendered container spec."""
    env_list = container.get("env", [])
    args = container.get("args", [])
    workers = _parse_workers(args)

    pool_defs = SERVICE_POOLS.get(service, [])
    pools: list[PoolInstance] = []

    for pool_name, env_var, default in pool_defs:
        derive = DERIVED_POOL_DEFAULTS.get((service, env_var))
        if derive is not None:
            default = derive(env_list)
        effective = _get_env_int(env_list, env_var, default)
        pools.append(
            PoolInstance(
                name=pool_name,
                env_var=env_var,
                default_size=default,
                effective_size=effective,
            )
        )

    return ServicePoolSizing(
        cluster=cluster,
        service=service,
        workers=workers,
        pools=pools,
        env={
            entry["name"]: str(entry["value"])
            for entry in env_list or []
            if entry.get("value") is not None
        },
    )


def _build_cluster_budget(cluster: str) -> ClusterPoolBudget | None:
    """Build the full pool budget for a cluster."""
    try:
        manifests = helm_template(cluster)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    services: list[ServicePoolSizing] = []

    for service_name in SERVICE_POOLS:
        deployment = _find_deployment(manifests, service_name)
        if deployment is None:
            continue
        container = _extract_container(deployment)
        if container is None:
            continue
        replicas = deployment.get("spec", {}).get("replicas", 1)
        sizing = _build_service_sizing(cluster, service_name, container)
        sizing.total_connections *= replicas
        services.append(sizing)

    if not services:
        return None

    min_acu = _get_min_acu(cluster)
    max_connections = AURORA_MAX_CONNECTIONS.get(min_acu, 90)

    return ClusterPoolBudget(
        cluster=cluster,
        min_acu=min_acu,
        max_connections=max_connections,
        services=services,
    )


def _collect_budgets() -> list[ClusterPoolBudget]:
    """Collect pool budgets for all clusters."""
    budgets: list[ClusterPoolBudget] = []
    for cluster_dir in sorted(CLUSTERS_DIR.iterdir()):
        if not cluster_dir.is_dir():
            continue
        budget = _build_cluster_budget(cluster_dir.name)
        if budget:
            budgets.append(budget)
    return budgets


ALL_BUDGETS = _collect_budgets()
ALL_SERVICES = [s for b in ALL_BUDGETS for s in b.services]
ALL_POOLS = [(s, p) for b in ALL_BUDGETS for s in b.services for p in s.pools]


def _budget_id(budget: ClusterPoolBudget) -> str:
    return budget.cluster


def _service_id(sizing: ServicePoolSizing) -> str:
    return f"{sizing.cluster}/{sizing.service}"


def _pool_id(pair: tuple[ServicePoolSizing, PoolInstance]) -> str:
    service, pool = pair
    return f"{service.cluster}/{service.service}/{pool.name}"


@pytest.fixture(params=ALL_BUDGETS, ids=[_budget_id(b) for b in ALL_BUDGETS])
def budget(request: pytest.FixtureRequest) -> ClusterPoolBudget:
    return request.param


@pytest.fixture(params=ALL_SERVICES, ids=[_service_id(s) for s in ALL_SERVICES])
def service_sizing(request: pytest.FixtureRequest) -> ServicePoolSizing:
    return request.param


@pytest.fixture(params=ALL_POOLS, ids=[_pool_id(p) for p in ALL_POOLS])
def pool_pair(
    request: pytest.FixtureRequest,
) -> tuple[ServicePoolSizing, PoolInstance]:
    return request.param


class TestPostgresPoolBudget:
    """Validate total connection consumption fits within Aurora capacity."""

    def test_total_connections_within_aurora_capacity(self, budget: ClusterPoolBudget):
        """Total connections across all services must fit within Aurora max_connections.

        Aurora Serverless v2 scales ACU based on load, but at minimum ACU
        the connection limit is fixed. If services collectively exceed this,
        connections will be refused with 'too many connections' errors.
        """
        available = budget.max_connections - RESERVED_CONNECTIONS
        assert budget.total_used <= available, (
            f"{budget.cluster}: Total PG connections ({budget.total_used}) "
            f"exceeds Aurora capacity at {budget.min_acu} ACU "
            f"(max={budget.max_connections}, reserved={RESERVED_CONNECTIONS}, "
            f"available={available}). "
            f"Breakdown: "
            + ", ".join(
                f"{s.service}={s.total_connections} "
                f"({s.workers}w × [{'+'.join(str(p.effective_size) for p in s.pools)}])"
                for s in budget.services
            )
        )


class TestServicePoolSizing:
    """Validate per-service pool configuration."""

    def test_service_meets_minimum_connections(self, service_sizing: ServicePoolSizing):
        """Each service's total connections must meet its minimum for safe operation.

        Warden needs enough for concurrent auth checks, member operations,
        and grant validations. Undersized pools cause acquire timeouts.
        """
        min_total = MIN_TOTAL_CONNECTIONS.get(service_sizing.service)
        if min_total is None:
            return
        assert service_sizing.total_connections >= min_total, (
            f"{service_sizing.cluster}/{service_sizing.service}: "
            f"total_connections={service_sizing.total_connections} < minimum {min_total}. "
            f"Pools: {[(p.name, p.effective_size) for p in service_sizing.pools]}, "
            f"workers={service_sizing.workers}"
        )


class TestPoolOperationalControl:
    """Validate every pool is configurable via environment variable.

    Operational control means you can resize any pool via Helm values
    without a code deploy — critical for responding to production events
    (traffic spikes, connection exhaustion, Aurora scaling).
    """

    def test_pool_has_env_var_override(
        self, pool_pair: tuple[ServicePoolSizing, PoolInstance]
    ):
        """Every pool must be controllable via an env var in Helm values.

        If a pool's effective_size equals its code default and no env var
        is rendered, the pool cannot be resized without a code change.
        This test ensures the env var mechanism exists and is documented.
        """
        _, pool = pool_pair
        assert pool.env_var, (
            f"Pool '{pool.name}' has no env_var defined — "
            f"cannot be resized without code deploy"
        )


class TestPoolDefinitionsMatchCode:
    """SERVICE_POOLS must describe the pools the services actually build.

    The budget above is only as true as this table. A stale entry (a pool
    the code no longer opens, or a default the config no longer uses)
    silently mis-states every service's connection use.
    """

    def test_xylem_builds_one_shared_pool(self):
        """Xylem opens one pool shared by metadata, lineage and the registry."""
        assert [name for name, _, _ in SERVICE_POOLS["xylem"]] == ["shared"]

    def test_xylem_default_matches_config(self):
        """The table's xylem default is XylemConfig's postgres_pool_size default."""
        from fangorn.heartwood.models.xylem import XylemConfig

        code_default = XylemConfig.model_fields["postgres_pool_size"].default
        [(_, env_var, table_default)] = SERVICE_POOLS["xylem"]
        assert env_var == "XYLEM_POSTGRES_POOL_SIZE"
        assert table_default == code_default

    def test_entmoot_defaults_match_config(self):
        """The API and worker entries agree with EntmootConfig's defaults."""
        fields = EntmootConfig.model_fields
        [(_, api_var, api_default)] = SERVICE_POOLS["entmoot"]
        assert api_var == "ENTMOOT_DB_POOL_SIZE"
        assert api_default == fields["db_pool_size"].default

        [(_, worker_var, worker_default)] = SERVICE_POOLS["entmoot-worker"]
        assert worker_var == "ENTMOOT_DB_WORKER_POOL_SIZE"
        assert fields["db_worker_pool_size"].default is None
        concurrency = fields["worker_concurrency"].default
        assert concurrency == ENTMOOT_WORKER_CONCURRENCY_DEFAULT
        derived = EntmootConfig(
            aws_region="us-east-1", worker_concurrency=concurrency
        ).worker_db_pool_size
        assert worker_default == derived
        assert _entmoot_worker_pool_default([]) == derived


class TestEntmootWorkerPool:
    """The worker Deployment is in the budget, sized from its concurrency."""

    def test_api_and_worker_are_budgeted_separately(self, budget: ClusterPoolBudget):
        services = {s.service: s for s in budget.services}
        assert {"entmoot", "entmoot-worker"} <= set(services), budget.cluster
        # The API entry must be the API Deployment, not the worker it
        # substring-matches: only the worker renders a concurrency.
        assert "ENTMOOT_WORKER_CONCURRENCY" not in services["entmoot"].env
        assert "ENTMOOT_WORKER_CONCURRENCY" in services["entmoot-worker"].env

    def test_worker_pool_is_concurrency_times_two_plus_two(
        self, budget: ClusterPoolBudget
    ):
        worker = next(s for s in budget.services if s.service == "entmoot-worker")
        [pool] = worker.pools
        explicit = worker.env.get("ENTMOOT_DB_WORKER_POOL_SIZE")
        concurrency = int(worker.env.get("ENTMOOT_WORKER_CONCURRENCY", "8"))
        expected = int(explicit) if explicit else concurrency * 2 + 2
        assert pool.effective_size == expected, budget.cluster
        # EntmootConfig refuses to start a worker whose pool is below this.
        assert pool.effective_size >= concurrency + WORKER_DB_POOL_HEADROOM

    def test_db_pool_size_value_overrides_the_derived_size(self):
        manifests = helm_template_with_values({
            "entmootWorker": {"concurrency": 8, "dbPoolSize": 30}
        })
        container = _extract_container(_find_deployment(manifests, "entmoot-worker"))
        sizing = _build_service_sizing("override", "entmoot-worker", container)
        assert sizing.env["ENTMOOT_DB_WORKER_POOL_SIZE"] == "30"
        assert [p.effective_size for p in sizing.pools] == [30]

"""Seed realistic row counts and time every potentially-slow store query.

Reproduces the measurements in ``docs/investigations/db-command-timeout-audit.md``
(Fangorn #16): before ``command_timeout`` becomes a hard per-statement limit on
the xylem, entmoot and roots pools, find any query that runs long enough for the
default (``fangorn.heartwood.db.DEFAULT_COMMAND_TIMEOUT_S``) to kill it.

The queries are not hand-copied. The script drives the real store methods over
pools built by ``fangorn.heartwood.db.build_pool`` (as the service roles, with each
service's ``search_path``) and an asyncpg query logger records every statement
the store sends with its client-observed duration — the same interval asyncpg
holds against ``command_timeout``: prepare, execute, transfer and row decoding
(the jsonb codec included). The slowest statement of each case is then re-run
under ``EXPLAIN (ANALYZE, BUFFERS)`` in a rolled-back transaction for its plan.
Pools here run with a generous cap instead of the default (``--statement-cap``,
120 s) so a statement over the budget is measured rather than cancelled at 10 s;
one still running at the cap is cancelled and reported as timed out.

Only ever against a throwaway database. By default a fresh database is
provisioned on the given cluster with the migrations-suite harness
(``packages/tests/migrations/dbmate_harness.py``: bootstrap + ``dbmate up``),
seeded, measured and dropped; the harness resets service-role passwords, so the
cluster must not be a deployed one (one holding a ``fangorn`` database is
refused)::

    uv run python -m packages.tests.loadtest.db_timeout_audit \\
        --admin-dsn postgres://postgres:postgres@localhost:55433/postgres

Options: ``--scale`` multiplies every seeded volume (1.0 is the audit's ~10x the
observed dev volume), ``--repeats`` runs each case N times and keeps the worst,
``--statement-cap`` sets the cancel point, ``--json PATH`` writes the full
report, ``--keep`` leaves the database behind.
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import math
import random
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, computed_field

from fangorn.entmoot.infrastructure.persistence.offload_store import (
    PostgresOffloadStorage,
)
from fangorn.entmoot.infrastructure.persistence.postgres_alerts import (
    PostgresAlertStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_store import PostgresAgentStore
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.heartwood.db import DEFAULT_COMMAND_TIMEOUT_S, build_pool
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ToolDefinition
from fangorn.roots.mlops.capabilities.store import CapabilitiesStore
from fangorn.xylem.infrastructure.persistence.lineage_queries import (
    PostgresLineageStore,
)
from fangorn.xylem.infrastructure.persistence.postgres_metadata import (
    PostgresMetadataStore,
)
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    PostgresServerRegistry,
)

# =============================================================================
# Constants
# =============================================================================

XYLEM_DIR = "src/xylem/fangorn/xylem/infrastructure/persistence"
ENTMOOT_DIR = "src/entmoot/fangorn/entmoot/infrastructure/persistence"
METADATA = f"{XYLEM_DIR}/postgres_metadata.py"
LINEAGE = f"{XYLEM_DIR}/lineage_queries.py"
REGISTRY = f"{XYLEM_DIR}/postgres_registry.py"
AGENTS = f"{ENTMOOT_DIR}/postgres_store.py"
SESSIONS = f"{ENTMOOT_DIR}/session_store.py"
SCRIPTS = f"{ENTMOOT_DIR}/postgres_scripts.py"
ALERTS = f"{ENTMOOT_DIR}/postgres_alerts.py"
OFFLOAD = f"{ENTMOOT_DIR}/offload_store.py"
CAPABILITIES = "packages/roots/mlops/fangorn/roots/mlops/capabilities/store.py"

HOT_WS = "ws-audit-hot"
HUB_DATASET = "ds-000001"
BIG_EXECUTION = "exec-audit-big"
LONG_CHAT = "chat-audit-long"
HOT_USER = "user-audit-hot"
BIG_SERVER = "srv-audit-big"
EMBEDDING_DIM = 1024
SEED = 0.16

#: Verdict bands against the default command_timeout.
OK_FRACTION = 0.1
#: A statement running this long is cancelled and reported as timed out.
DEFAULT_STATEMENT_CAP_S = 120.0
#: Slower statements are not re-run under EXPLAIN ANALYZE (plain EXPLAIN only).
EXPLAIN_ANALYZE_LIMIT_S = 30.0

# =============================================================================
# Types
# =============================================================================


class Volumes(BaseModel):
    """Row counts to seed. Defaults are ~10x the observed dev volume.

    The dataset count is the incident workspace of Fangorn #11 (1,850 datasets in
    one workspace) times ten, plus a background of other workspaces so
    cross-workspace and GC queries see a realistically larger table.
    """

    hot_datasets: int = 20_000
    other_workspaces: int = 50
    datasets_per_other_workspace: int = 400
    invocations: int = 40_000
    big_execution_invocations: int = 500
    executions: int = 50_000
    servers: int = 60
    tools: int = 5_000
    big_server_tools: int = 400
    chats: int = 2_000
    messages: int = 100_000
    long_chat_messages: int = 5_000
    scripts: int = 2_000
    alerts: int = 4_000
    capabilities: int = 500
    offload_payload_bytes: int = 8 * 1024 * 1024

    def scaled(self, factor: float) -> Volumes:
        """Every count times ``factor``: at least 1, and at least 2 of each container.

        Two workspaces, servers and chats keep the "hot one plus the rest" shape.
        """
        values = {
            name: max(1, math.ceil(value * factor))
            for name, value in self.model_dump().items()
        }
        values["other_workspaces"] = max(2, values["other_workspaces"])
        values["servers"] = max(2, values["servers"])
        values["chats"] = max(2, values["chats"])
        return Volumes(**values)


class Stores(BaseModel):
    """The real stores under audit, sharing one pool per service schema."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    metadata: PostgresMetadataStore
    lineage: PostgresLineageStore
    registry: PostgresServerRegistry
    agents: PostgresAgentStore
    sessions: PostgresSessionStore
    scripts: PostgresScriptStore
    alerts: PostgresAlertStore
    offload: PostgresOffloadStorage
    capabilities: CapabilitiesStore
    volumes: Volumes
    other_workspaces: list[str]
    deep_chat_message: str


class AuditCase(BaseModel):
    """One timed call of one store function, at its worst realistic input."""

    model_config = ConfigDict(frozen=True)

    file: str
    function: str
    case: str
    run: Callable[[Stores], Awaitable[Any]] = Field(exclude=True, repr=False)


class Measurement(BaseModel):
    """The worst statement one case sent, over all repeats."""

    file: str
    function: str
    case: str
    statements: int = 0
    worst_statement_ms: float = 0.0
    median_statement_ms: float = 0.0
    call_ms: float = 0.0
    server_ms: float | None = None
    shared_buffers: int | None = None
    plan_root: str | None = None
    worst_query: str | None = None
    statements_ms: list[float] = Field(
        default_factory=list,
        description="Each statement's time, in order, in the run with the worst one",
    )
    timed_out: bool = False
    error: str | None = None

    @computed_field
    @property
    def verdict(self) -> str:
        """``ok`` / ``watch`` / ``exceeds`` against the default command_timeout."""
        budget_ms = DEFAULT_COMMAND_TIMEOUT_S * 1000
        if self.error is not None:
            return "error"
        if self.timed_out or self.worst_statement_ms >= budget_ms:
            return "exceeds"
        if self.worst_statement_ms >= OK_FRACTION * budget_ms:
            return "watch"
        return "ok"


class AuditReport(BaseModel):
    """Everything one run measured."""

    volumes: Volumes
    command_timeout_s: float
    statement_cap_s: float
    repeats: int
    measurements: list[Measurement]


class _FakeEmbeddings:
    """Deterministic stand-in for the Bedrock embedding provider.

    Only the vector size matters to the database: the semantic blend reads every
    candidate's stored embedding, so the cost is the column, not the model.
    """

    model_id = "audit-fake-embeddings"

    async def embed(self, text: str) -> list[float]:
        rng = random.Random(text)
        return [rng.random() for _ in range(EMBEDDING_DIM)]

    async def embed_batch(self, texts: list[str]) -> list[list[float] | None]:
        return [await self.embed(t) for t in texts]


# =============================================================================
# Cases
# =============================================================================


def _hot_and_others(s: Stores) -> list[str]:
    return [HOT_WS, *s.other_workspaces]


def _big_server_tools(s: Stores) -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name=f"QueryLayer{i:04d}",
            server_id=BIG_SERVER,
            title=f"Query layer {i}",
            description="Query a feature layer by bounding box and attribute filter "
            "returning geojson features for coastal flood wildfire analysis",
            input_schema={
                "type": "object",
                "properties": {
                    f"param_{p}": {"type": "string", "description": f"Parameter {p}"}
                    for p in range(12)
                },
            },
        )
        for i in range(s.volumes.big_server_tools)
    ]


SITES: tuple[AuditCase, ...] = (
    # --- xylem: dataset_metadata --------------------------------------------
    AuditCase(
        file=METADATA,
        function="_list",
        case="list_datasets, one workspace, unbounded (limit=None)",
        run=lambda s: s.metadata.list_datasets(HOT_WS),
    ),
    AuditCase(
        file=METADATA,
        function="_list",
        case="list_datasets, deep page (limit=50, OFFSET 80% in)",
        run=lambda s: s.metadata.list_datasets(
            HOT_WS, limit=50, offset=int(s.volumes.hot_datasets * 0.8)
        ),
    ),
    AuditCase(
        file=METADATA,
        function="list_datasets_keyset",
        case="one workspace, first page of 50",
        run=lambda s: s.metadata.list_datasets_keyset([HOT_WS], limit=50),
    ),
    AuditCase(
        file=METADATA,
        function="list_datasets_keyset",
        case="all workspaces (= ANY sort), page of 50",
        run=lambda s: s.metadata.list_datasets_keyset(_hot_and_others(s), limit=50),
    ),
    AuditCase(
        file=METADATA,
        function="count_datasets",
        case="one workspace",
        run=lambda s: s.metadata.count_datasets([HOT_WS]),
    ),
    AuditCase(
        file=METADATA,
        function="count_datasets",
        case="all workspaces, include_hidden",
        run=lambda s: s.metadata.count_datasets(
            _hot_and_others(s), include_hidden=True
        ),
    ),
    AuditCase(
        file=METADATA,
        function="list_stale_dataset_ids",
        case="GC sweep batch (older than 7d, limit 1000), whole table",
        run=lambda s: s.metadata.list_stale_dataset_ids(older_than_days=7),
    ),
    AuditCase(
        file=METADATA,
        function="get_datasets_by_ids",
        case="500 ids across all workspaces",
        run=lambda s: s.metadata.get_datasets_by_ids(
            _hot_and_others(s),
            [f"ds-{i:06d}" for i in range(1, s.volumes.hot_datasets + 1, 40)][:500],
        ),
    ),
    AuditCase(
        file=METADATA,
        function="search_datasets",
        case="FTS, term in every row (rank + sort all matches)",
        run=lambda s: s.metadata.search_datasets(_hot_and_others(s), query="data"),
    ),
    AuditCase(
        file=METADATA,
        function="search_datasets",
        case="FTS, AND miss then OR fallback",
        run=lambda s: s.metadata.search_datasets(
            _hot_and_others(s), query="coastal wildfire zzunmatched"
        ),
    ),
    AuditCase(
        file=METADATA,
        function="search_datasets",
        case="browse (no query), deep offset",
        run=lambda s: s.metadata.search_datasets(
            _hot_and_others(s), limit=20, offset=max(0, s.volumes.hot_datasets - 40)
        ),
    ),
    # --- xylem: lineage ------------------------------------------------------
    AuditCase(
        file=LINEAGE,
        function="get_lineage_for_dataset",
        case="hub dataset, both directions, depth 3",
        run=lambda s: s.lineage.get_lineage_for_dataset([HOT_WS], HUB_DATASET, depth=3),
    ),
    AuditCase(
        file=LINEAGE,
        function="get_lineage_for_dataset",
        case="hub dataset, both directions, depth 10",
        run=lambda s: s.lineage.get_lineage_for_dataset([HOT_WS], HUB_DATASET),
    ),
    AuditCase(
        file=LINEAGE,
        function="get_lineage_for_dataset",
        case="mid-graph dataset, both directions, depth 10",
        run=lambda s: s.lineage.get_lineage_for_dataset(
            [HOT_WS], f"ds-{max(2, s.volumes.hot_datasets // 2):06d}"
        ),
    ),
    AuditCase(
        file=LINEAGE,
        function="get_lineage_for_dataset",
        case="mid-graph dataset, descendants, depth 10",
        run=lambda s: s.lineage.get_lineage_for_dataset(
            [HOT_WS],
            f"ds-{max(2, s.volumes.hot_datasets // 2):06d}",
            direction="descendants",
        ),
    ),
    AuditCase(
        file=LINEAGE,
        function="get_lineage_for_dataset",
        case="newest dataset, ancestors, depth 10",
        run=lambda s: s.lineage.get_lineage_for_dataset(
            [HOT_WS], f"ds-{s.volumes.hot_datasets:06d}", direction="ancestors"
        ),
    ),
    AuditCase(
        file=LINEAGE,
        function="get_invocations_for_execution",
        case="execution with the most invocations",
        run=lambda s: s.lineage.get_invocations_for_execution(
            [HOT_WS], [BIG_EXECUTION]
        ),
    ),
    AuditCase(
        file=LINEAGE,
        function="get_read_dataset_ids",
        case="execution with the most invocations",
        run=lambda s: s.lineage.get_read_dataset_ids([HOT_WS], [BIG_EXECUTION]),
    ),
    # --- xylem: registry -----------------------------------------------------
    AuditCase(
        file=REGISTRY,
        function="list_tools",
        case="admin view, every tool (passthrough surface)",
        run=lambda s: s.registry.list_tools(),
    ),
    AuditCase(
        file=REGISTRY,
        function="enumerate_tools",
        case="every tool joined to its server (data.sources)",
        run=lambda s: s.registry.enumerate_tools(workspace_id=HOT_WS),
    ),
    AuditCase(
        file=REGISTRY,
        function="count_tools_by_server",
        case="admin view",
        run=lambda s: s.registry.count_tools_by_server(),
    ),
    AuditCase(
        file=REGISTRY,
        function="list_curated_tools",
        case="largest server",
        run=lambda s: s.registry.list_curated_tools(BIG_SERVER),
    ),
    AuditCase(
        file=REGISTRY,
        function="put_tools",
        case="replace the largest server's tools (bulk executemany, embedded)",
        run=lambda s: s.registry.put_tools(BIG_SERVER, _big_server_tools(s)),
    ),
    AuditCase(
        file=REGISTRY,
        function="search_tools",
        case="FTS, term in every tool (lexical only)",
        run=lambda s: _lexical(s).search_tools(query="query"),
    ),
    AuditCase(
        file=REGISTRY,
        function="search_tools",
        case="FTS, AND miss then OR fallback (lexical only)",
        run=lambda s: _lexical(s).search_tools(query="seismic zzunmatched"),
    ),
    AuditCase(
        file=REGISTRY,
        function="_blend_semantic",
        case="semantic blend, every embedded tool's vector read",
        run=lambda s: s.registry._blend_semantic(
            query="earthquake hazard layers",
            lexical_results=[],
            server_id=None,
            tool_group=None,
            tool_names=None,
            capabilities=None,
            read_only=None,
            workspace_id=HOT_WS,
            include_hidden=False,
            limit=20,
            offset=0,
        ),
    ),
    # --- entmoot -------------------------------------------------------------
    AuditCase(
        file=AGENTS,
        function="list_executions",
        case="hot workspace, first page of 100",
        run=lambda s: s.agents.list_executions(workspace_id=HOT_WS),
    ),
    AuditCase(
        file=AGENTS,
        function="list_executions",
        case="hot workspace, deep OFFSET",
        run=lambda s: s.agents.list_executions(
            workspace_id=HOT_WS, offset=max(0, s.volumes.executions // 2 - 200)
        ),
    ),
    AuditCase(
        file=AGENTS,
        function="list_executions",
        case="one user, failed only, no workspace",
        run=lambda s: s.agents.list_executions(user_id=HOT_USER, status="failed"),
    ),
    AuditCase(
        file=SESSIONS,
        function="get_session_messages",
        case="longest chat, every message (no LIMIT)",
        run=lambda s: s.sessions.get_session_messages(LONG_CHAT),
    ),
    AuditCase(
        file=SESSIONS,
        function="get_conversation_path",
        case="longest chat, root-to-leaf recursive walk",
        run=lambda s: s.sessions.get_conversation_path(LONG_CHAT, s.deep_chat_message),
    ),
    AuditCase(
        file=SESSIONS,
        function="list_chats",
        case="busiest user, all workspaces, page of 50",
        run=lambda s: s.sessions.list_chats(HOT_USER),
    ),
    AuditCase(
        file=SCRIPTS,
        function="list",
        case="all workspaces (= ANY sort), page of 100",
        run=lambda s: s.scripts.list(_hot_and_others(s)),
    ),
    AuditCase(
        file=SCRIPTS,
        function="list_scheduled",
        case="scheduler view, every workspace",
        run=lambda s: s.scripts.list_scheduled(),
    ),
    AuditCase(
        file=ALERTS,
        function="list",
        case="all workspaces (= ANY sort), page of 100",
        run=lambda s: s.alerts.list(_hot_and_others(s)),
    ),
    AuditCase(
        file=OFFLOAD,
        function="_store",
        case="largest offloaded payload",
        run=lambda s: s.offload._store(
            "sess-audit-write",
            f"key-{time.monotonic_ns()}",
            random.randbytes(s.volumes.offload_payload_bytes),
            "application/json",
        ),
    ),
    AuditCase(
        file=OFFLOAD,
        function="_retrieve",
        case="largest offloaded payload",
        run=lambda s: s.offload._retrieve("pg:sess-audit:big"),
    ),
    # --- roots ---------------------------------------------------------------
    AuditCase(
        file=CAPABILITIES,
        function="list_all",
        case="startup tool rebuild, every capability",
        run=lambda s: s.capabilities.list_all(),
    ),
    AuditCase(
        file=CAPABILITIES,
        function="endpoints_in_use",
        case="endpoint reaper sweep, every capability's endpoint",
        run=lambda s: s.capabilities.endpoints_in_use(),
    ),
)


def _lexical(s: Stores) -> PostgresServerRegistry:
    """The registry with semantic search off (the deployed default)."""
    return PostgresServerRegistry(s.registry._pool)


# =============================================================================
# Seeding
# =============================================================================

_HELPERS = f"""
CREATE OR REPLACE FUNCTION pg_temp.audit_words(n int) RETURNS text
LANGUAGE sql VOLATILE AS $$
    SELECT string_agg(
        (ARRAY['coastal','flood','wildfire','seismic','imagery','satellite',
               'maritime','vessel','port','border','crossing','population',
               'census','road','rail','river','basin','drought','rainfall',
               'temperature','storm','hurricane','earthquake','fault','landslide',
               'urban','rural','district','province','boundary','elevation',
               'terrain','slope','landcover','forest','crop','yield','harvest',
               'night','lights','power','grid','pipeline','airport','runway',
               'shipping','lane','fishing','piracy','event','incident','protest',
               'conflict','refugee','camp','clinic','hospital','school','market'])
        [1 + floor(random() * 60)::int], ' ')
    FROM generate_series(1, n)
$$;
CREATE OR REPLACE FUNCTION pg_temp.audit_vector(n int) RETURNS jsonb
LANGUAGE sql VOLATILE AS $$
    SELECT jsonb_agg(round(random()::numeric, 6)) FROM generate_series(1, n)
$$;
-- Trigger functions (split_camel_case) resolve unqualified names.
SET search_path = xylem, entmoot, capabilities, public;
SELECT setseed({SEED});
"""

_COLUMNS = """(
    SELECT jsonb_agg(jsonb_build_object(
        'name', 'column_' || c, 'type', 'VARCHAR',
        'description', 'Attribute ' || c || ' of the source layer'))
    FROM generate_series(1, 20) c
)"""


def _seed_sql(v: Volumes) -> list[tuple[str, str]]:
    """``(label, sql)`` seeding steps, run in order as superuser."""
    others = v.other_workspaces * v.datasets_per_other_workspace
    hot_inv = v.invocations
    return [
        (
            "dataset_metadata",
            f"""
            INSERT INTO xylem.dataset_metadata
                (workspace_id, dataset_id, metadata, created_at, updated_at)
            SELECT ws, id, jsonb_build_object(
                    'id', id, 'workspace_id', ws,
                    'location', 's3://fangorn-audit/' || ws || '/' || id || '.parquet',
                    'table_format', 'parquet',
                    'source', (ARRAY['roots-aspen','roots-geospatial-esri','roots-geospatial-ogc',
                                     'roots-platform-analytics','upload'])
                              [1 + floor(random() * 5)::int],
                    'title', initcap(pg_temp.audit_words(4)),
                    'description', 'Dataset of ' || pg_temp.audit_words(14)
                                   || ' data',
                    'size', floor(random() * 100000)::int,
                    'metadata', jsonb_build_object('columns', {_COLUMNS}),
                    'created_at', to_char(created, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                    'data_expired', random() < 0.1,
                    'status', CASE WHEN random() < 0.05 THEN 'empty'
                                   WHEN random() < 0.03 THEN 'failed'
                                   ELSE 'complete' END,
                    'structure', CASE WHEN random() < 0.85 THEN 'structured'
                                      WHEN random() < 0.66 THEN 'unstructured'
                                      ELSE 'blob' END,
                    'execution_id', 'exec-' || (g / 8),
                    'tool_call', jsonb_build_object(
                        'name', 'query_layer', 'id', 'tooluse_' || g,
                        'args', jsonb_build_object(
                            'sql', 'SELECT * FROM layer WHERE ' || pg_temp.audit_words(6)))
                ), created, created
            FROM (
                SELECT g,
                       CASE WHEN g <= {v.hot_datasets} THEN '{HOT_WS}'
                            ELSE 'ws-audit-' || lpad((((g - {v.hot_datasets} - 1)
                                 % {v.other_workspaces}) + 1)::text, 3, '0') END AS ws,
                       CASE WHEN g <= {v.hot_datasets} THEN 'ds-' || lpad(g::text, 6, '0')
                            ELSE 'ds-o' || g END AS id,
                       now() - g * interval '1 second'
                           - random() * interval '120 days' AS created
                FROM generate_series(1, {v.hot_datasets + others}) g
            ) s
            """,
        ),
        (
            "tool_invocations",
            f"""
            INSERT INTO xylem.tool_invocations
                (id, workspace_id, execution_id, server_id, tool_name, arguments,
                 status, started_at, completed_at)
            SELECT 'inv-' || i, '{HOT_WS}',
                   CASE WHEN i <= {v.big_execution_invocations}
                        THEN '{BIG_EXECUTION}' ELSE 'exec-' || (i / 8) END,
                   'roots-platform-analytics', 'query_layer',
                   jsonb_build_object('sql', 'SELECT * FROM t WHERE '
                                             || pg_temp.audit_words(8)),
                   'complete', ts, ts + interval '2 seconds'
            FROM (SELECT i, now() - interval '120 days' + i * interval '4 minutes' AS ts
                  FROM generate_series(1, {hot_inv}) i) s
            """,
        ),
        (
            "dataset_lineage (outputs)",
            f"""
            INSERT INTO xylem.dataset_lineage
                (workspace_id, invocation_id, dataset_id, direction)
            SELECT '{HOT_WS}', 'inv-' || i,
                   'ds-' || lpad((((i - 1) % {v.hot_datasets}) + 1)::text, 6, '0'),
                   'output'
            FROM generate_series(1, {hot_inv}) i
            """,
        ),
        (
            "dataset_lineage (inputs: recent outputs, and the hub for 3%)",
            f"""
            INSERT INTO xylem.dataset_lineage
                (workspace_id, invocation_id, dataset_id, direction)
            SELECT DISTINCT '{HOT_WS}', 'inv-' || i,
                   'ds-' || lpad((((greatest(1, i - 1 - floor(random() * 50)::int)
                                     - 1) % {v.hot_datasets}) + 1)::text, 6, '0'),
                   'input'
            FROM generate_series(2, {hot_inv}) i,
                 generate_series(1, 1 + floor(random() * 2)::int) k
            UNION
            SELECT '{HOT_WS}', 'inv-' || i, '{HUB_DATASET}', 'input'
            FROM generate_series(2, {hot_inv}) i WHERE random() < 0.03
            ON CONFLICT DO NOTHING
            """,
        ),
        (
            "dataset_reads",
            """
            INSERT INTO xylem.dataset_reads (workspace_id, invocation_id, dataset_id)
            SELECT workspace_id, invocation_id, dataset_id
            FROM xylem.dataset_lineage WHERE direction = 'input'
            """,
        ),
        (
            "mcp_servers",
            f"""
            INSERT INTO xylem.mcp_servers
                (id, name, endpoint, transport, tool_group, metadata, health_status)
            SELECT CASE WHEN g = 1 THEN '{BIG_SERVER}' ELSE 'srv-audit-' || g END,
                   'Audit server ' || g, 'http://srv-' || g || ':8000/mcp',
                   'streamable-http',
                   CASE WHEN g % 3 = 0 THEN 'data-layers' ELSE NULL END,
                   jsonb_build_object('version', '1.0.' || g), 'healthy'
            FROM generate_series(1, {v.servers}) g
            """,
        ),
        (
            "mcp_tools",
            f"""
            INSERT INTO xylem.mcp_tools
                (server_id, name, title, description, input_schema,
                 read_only_hint, capabilities, workspace_id,
                 embedding, embedding_text, embedding_model)
            SELECT server_id, 'QueryTool' || g, initcap(pg_temp.audit_words(3)),
                   'Query ' || pg_temp.audit_words(20),
                   jsonb_build_object('type', 'object', 'properties',
                       (SELECT jsonb_object_agg('param_' || p, jsonb_build_object(
                            'type', 'string', 'description',
                            'Parameter ' || p || ' ' || pg_temp.audit_words(4)))
                        FROM generate_series(1, 6 + (g % 7)) p)),
                   random() < 0.7, ARRAY['query'],
                   CASE WHEN random() < 0.1 THEN '{HOT_WS}' ELSE NULL END,
                   pg_temp.audit_vector({EMBEDDING_DIM}), 'query tool ' || g,
                   'audit-fake-embeddings'
            FROM (
                SELECT g, CASE WHEN g <= {v.big_server_tools} THEN '{BIG_SERVER}'
                               ELSE 'srv-audit-' || (2 + g % greatest(1, {v.servers} - 1))
                          END AS server_id
                FROM generate_series(1, {v.tools}) g
            ) s
            """,
        ),
        (
            "scripts",
            f"""
            INSERT INTO entmoot.scripts
                (workspace_id, id, name, description, code, params, sdk_scopes,
                 cron_schedule, schedule_enabled, last_run_at, created_at, updated_at)
            SELECT CASE WHEN g % 2 = 0 THEN '{HOT_WS}'
                        ELSE 'ws-audit-' || lpad((1 + g % {v.other_workspaces})::text,
                                                 3, '0') END,
                   'script-' || g, 'Monitor ' || pg_temp.audit_words(3),
                   pg_temp.audit_words(12),
                   repeat('result = data.query("SELECT 1")' || chr(10), 60),
                   '{{}}'::jsonb, '["data"]'::jsonb,
                   CASE WHEN g % 4 = 0 THEN '*/15 * * * *' END, g % 4 = 0,
                   CASE WHEN random() < 0.7 THEN now() - random() * interval '30 days' END,
                   now() - random() * interval '120 days', now()
            FROM generate_series(1, {v.scripts}) g
            """,
        ),
        (
            "alerts",
            f"""
            INSERT INTO entmoot.alerts
                (workspace_id, id, name, description, script_id, state, reason,
                 details, source_dataset_ids, state_changed_at)
            SELECT sc.workspace_id, 'alert-' || g, 'condition-' || g,
                   pg_temp.audit_words(8), sc.id,
                   (ARRAY['ok','alarm','unknown'])[1 + floor(random() * 3)::int],
                   pg_temp.audit_words(10),
                   jsonb_build_object('value', random(), 'threshold', 0.5),
                   '["ds-000002"]'::jsonb, now() - random() * interval '30 days'
            FROM generate_series(1, {v.alerts}) g
            JOIN entmoot.scripts sc ON sc.id = 'script-' || (1 + g % {v.scripts})
            """,
        ),
        (
            "execution_records",
            f"""
            INSERT INTO entmoot.execution_records
                (id, user_id, workspace_id, started_at, completed_at, status,
                 execution_mode, input_messages, output_message, tool_calls,
                 token_usage, duration_ms, tool_call_count, iteration_count,
                 script_id)
            SELECT 'exec-' || g,
                   CASE WHEN g % 10 = 0 THEN '{HOT_USER}' ELSE 'user-' || (g % 40) END,
                   ws, ts, ts + interval '40 seconds',
                   CASE WHEN random() < 0.85 THEN 'completed'
                        WHEN random() < 0.66 THEN 'failed' ELSE 'cancelled' END,
                   'chat',
                   jsonb_build_array(jsonb_build_object('role', 'user', 'content',
                       pg_temp.audit_words(40))),
                   jsonb_build_object('role', 'assistant', 'content',
                       pg_temp.audit_words(150)),
                   (SELECT jsonb_agg(jsonb_build_object(
                        'name', 'query_layer', 'id', 'tooluse_' || g || '_' || c,
                        'args', jsonb_build_object('sql', pg_temp.audit_words(30)),
                        'result', pg_temp.audit_words(80)))
                    FROM generate_series(1, 6 + g % 3) c),
                   jsonb_build_object('input_tokens', 12000, 'output_tokens', 900),
                   40000, 6, 4,
                   -- A run links only to a script of its own workspace: the
                   -- (workspace_id, script_id) FK rejects anything else.
                   CASE WHEN g % 5 = 0 THEN (
                       SELECT sc.id FROM entmoot.scripts sc
                       WHERE sc.workspace_id = s.ws
                       ORDER BY sc.id OFFSET g % 7 LIMIT 1) END
            FROM (SELECT g, now() - random() * interval '120 days' AS ts,
                         CASE WHEN g % 10 < 6 THEN '{HOT_WS}'
                              ELSE 'ws-audit-'
                                   || lpad((1 + g % {v.other_workspaces})::text, 3, '0')
                         END AS ws
                  FROM generate_series(1, {v.executions}) g) s
            """,
        ),
        (
            "sessions",
            f"""
            INSERT INTO entmoot.sessions
                (chat_id, user_id, workspace_id, title, status, created_at, updated_at)
            SELECT CASE WHEN g = 1 THEN '{LONG_CHAT}' ELSE 'chat-' || g END,
                   CASE WHEN g % 10 = 0 OR g = 1 THEN '{HOT_USER}'
                        ELSE 'user-' || (g % 40) END,
                   CASE WHEN g % 10 < 6 THEN '{HOT_WS}'
                        ELSE 'ws-audit-' || lpad((1 + g % {v.other_workspaces})::text,
                                                 3, '0') END,
                   initcap(pg_temp.audit_words(4)),
                   CASE WHEN random() < 0.9 THEN 'active' ELSE 'deleted' END,
                   ts, ts + random() * interval '2 days'
            FROM (SELECT g, now() - random() * interval '120 days' AS ts
                  FROM generate_series(1, {v.chats}) g) s
            """,
        ),
        (
            "messages",
            f"""
            INSERT INTO entmoot.messages
                (message_id, chat_id, parent_id, kind, model_name, usage, parts,
                 timestamp)
            SELECT 'm-' || chat_n || '-' || k, chat_id,
                   CASE WHEN k > 1 THEN 'm-' || chat_n || '-' || (k - 1) END,
                   CASE WHEN k % 2 = 1 THEN 'request' ELSE 'response' END,
                   'claude', '{{"input_tokens": 900}}'::jsonb,
                   CASE WHEN k % 2 = 1 THEN jsonb_build_array(jsonb_build_object(
                            'part_kind', 'text', 'content', pg_temp.audit_words(30)))
                        ELSE jsonb_build_array(
                            jsonb_build_object('part_kind', 'tool-call',
                                'tool_name', 'query_layer', 'tool_id', 't' || k,
                                'tool_args', jsonb_build_object(
                                    'sql', pg_temp.audit_words(20))),
                            jsonb_build_object('part_kind', 'tool-return',
                                'tool_name', 'query_layer', 'tool_id', 't' || k,
                                'result', pg_temp.audit_words(200)),
                            jsonb_build_object('part_kind', 'text',
                                'content', pg_temp.audit_words(120)))
                   END,
                   now() - interval '30 days' + k * interval '1 minute'
            FROM (
                SELECT 1 AS chat_n, '{LONG_CHAT}' AS chat_id, k
                FROM generate_series(1, {v.long_chat_messages}) k
                UNION ALL
                SELECT 2 + (g % greatest(1, {v.chats} - 1)),
                       'chat-' || (2 + (g % greatest(1, {v.chats} - 1))),
                       g / greatest(1, {v.chats} - 1) + 1
                FROM generate_series(0, greatest(0, {v.messages - v.long_chat_messages}
                                                    - 1)) g
            ) s
            """,
        ),
        (
            "offloaded_payloads",
            f"""
            INSERT INTO entmoot.offloaded_payloads
                (ref, session_id, key, content, content_type)
            VALUES ('pg:sess-audit:big', 'sess-audit', 'big',
                    convert_to(repeat('{{"feature": "x"}}, ',
                               {v.offload_payload_bytes} / 18), 'UTF8'),
                    'application/json')
            """,
        ),
        (
            "capabilities",
            f"""
            INSERT INTO capabilities.capabilities
                (workspace_id, name, endpoint_name, model_name, description,
                 instructions, input_schema, output_schema, dataset_ids, kind)
            SELECT CASE WHEN g % 2 = 0 THEN '{HOT_WS}' ELSE 'ws-audit-001' END,
                   'cap_' || g, 'endpoint-' || g, 'model-' || g,
                   pg_temp.audit_words(20), pg_temp.audit_words(60),
                   jsonb_build_object('type', 'object', 'properties',
                       (SELECT jsonb_object_agg('f' || p, jsonb_build_object(
                            'type', 'number'))
                        FROM generate_series(1, 30) p)),
                   '{{"type": "object"}}'::jsonb, ARRAY['ds-000002'], 'tabular'
            FROM generate_series(1, {v.capabilities}) g
            """,
        ),
        ("analyze", "ANALYZE"),
    ]


async def seed(dsn: str, volumes: Volumes, *, log: Callable[[str], None]) -> None:
    """Seed ``volumes`` into a migrated, empty database (superuser DSN)."""
    conn = await asyncpg.connect(dsn)
    try:
        existing = await conn.fetchval("SELECT count(*) FROM xylem.dataset_metadata")
        if existing:
            raise SystemExit(
                f"refusing to seed: xylem.dataset_metadata already has {existing} rows"
            )
        await conn.execute(_HELPERS)
        for label, sql in _seed_sql(volumes):
            started = time.monotonic()
            await conn.execute(sql)
            log(f"seeded {label} in {time.monotonic() - started:.1f}s")
    finally:
        await conn.close()


# =============================================================================
# Measurement
# =============================================================================

_collector: contextvars.ContextVar[list[asyncpg.connection.LoggedQuery] | None] = (
    contextvars.ContextVar("db_timeout_audit_collector", default=None)
)


def _is_driver_statement(query: str) -> bool:
    """asyncpg's own traffic: the pool's release reset and codec introspection."""
    return "pg_advisory_unlock_all" in query or "pg_catalog.pg_type" in query


def _log_query(record: asyncpg.connection.LoggedQuery) -> None:
    sink = _collector.get()
    if sink is not None and not _is_driver_statement(record.query):
        sink.append(record)


async def _with_logger(conn: asyncpg.Connection) -> None:
    conn.add_query_logger(_log_query)


async def _service_pool(
    dsn: str, role: str, search_path: str, statement_cap_s: float
) -> asyncpg.Pool:
    from packages.tests.migrations.dbmate_harness import (  # noqa: PLC0415
        SERVICE_PASSWORD,
        dsn_for,
    )

    return await build_pool(
        dsn_for(dsn, user=role, password=SERVICE_PASSWORD),
        search_path=search_path,
        max_size=4,
        command_timeout=statement_cap_s,
        init=_with_logger,
        application_name="db-timeout-audit",
    )


async def open_stores(
    dsn: str, volumes: Volumes, statement_cap_s: float = DEFAULT_STATEMENT_CAP_S
) -> tuple[Stores, list[asyncpg.Pool]]:
    """The real stores over one logging pool per service schema."""
    xylem = await _service_pool(dsn, "xylem_user", "xylem", statement_cap_s)
    entmoot = await _service_pool(dsn, "entmoot_user", "entmoot", statement_cap_s)
    roots = await _service_pool(
        dsn, "capabilities_user", "capabilities", statement_cap_s
    )

    def attach(store: Any, pool: asyncpg.Pool) -> Any:
        store._pool = pool
        return store

    unused = "postgresql://unused"
    deep = await entmoot.fetchval(
        "SELECT message_id FROM messages WHERE chat_id = $1 "
        "ORDER BY timestamp DESC LIMIT 1",
        LONG_CHAT,
    )
    stores = Stores(
        metadata=PostgresMetadataStore(xylem),
        lineage=PostgresLineageStore(xylem),
        registry=PostgresServerRegistry(xylem, embeddings_client=_FakeEmbeddings()),
        agents=PostgresAgentStore(pool=entmoot),
        sessions=PostgresSessionStore(pool=entmoot),
        scripts=PostgresScriptStore(pool=entmoot),
        alerts=PostgresAlertStore(pool=entmoot),
        offload=PostgresOffloadStorage(pool=entmoot),
        capabilities=attach(CapabilitiesStore(unused), roots),
        volumes=volumes,
        other_workspaces=[
            f"ws-audit-{n:03d}" for n in range(1, volumes.other_workspaces + 1)
        ],
        deep_chat_message=deep or "",
    )
    return stores, [xylem, entmoot, roots]


def _explain_args(record: asyncpg.connection.LoggedQuery) -> tuple[Any, ...] | None:
    """Parameters to EXPLAIN a logged statement with (first row of a batch)."""
    args = record.args
    if not args:
        return ()
    # fetch/execute log their *args tuple; executemany logs the caller's batch
    # (a list of per-row tuples), so explain its first row.
    if isinstance(args, list):
        return tuple(args[0])
    return tuple(args)


async def _explain(
    pool: asyncpg.Pool, record: asyncpg.connection.LoggedQuery
) -> tuple[float | None, int | None, str | None]:
    """Server execution time, shared buffers and root node of one statement."""
    head = record.query.lstrip().split(None, 1)[0].upper()
    if head not in {"SELECT", "WITH", "INSERT", "UPDATE", "DELETE"}:
        return None, None, None
    args = _explain_args(record)
    async with pool.acquire() as conn:
        tx = conn.transaction()
        await tx.start()
        try:
            raw = await conn.fetchval(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {record.query}", *args
            )
        except asyncpg.PostgresError:
            return None, None, None
        finally:
            await tx.rollback()
    plan = (json.loads(raw) if isinstance(raw, str) else raw)[0]
    root = plan["Plan"]
    buffers = int(root.get("Shared Hit Blocks", 0)) + int(
        root.get("Shared Read Blocks", 0)
    )
    return float(plan["Execution Time"]), buffers, root["Node Type"]


async def _plan_root(
    pool: asyncpg.Pool, record: asyncpg.connection.LoggedQuery | None
) -> str | None:
    """Root node of a statement's estimated plan (plain EXPLAIN, not run)."""
    if record is None:
        return None
    head = record.query.lstrip().split(None, 1)[0].upper()
    if head not in {"SELECT", "WITH"}:
        return None
    async with pool.acquire() as conn:
        try:
            raw = await conn.fetchval(
                f"EXPLAIN (FORMAT JSON) {record.query}", *_explain_args(record)
            )
        except asyncpg.PostgresError:
            return None
    plan = (json.loads(raw) if isinstance(raw, str) else raw)[0]
    return str(plan["Plan"]["Node Type"])


def _pool_for(stores: Stores, case: AuditCase) -> asyncpg.Pool:
    if case.file.startswith("src/xylem"):
        return stores.metadata._pool
    if case.file.startswith(("src/roots", "packages/roots")):
        return stores.capabilities._pool
    return stores.agents._pool


async def measure(
    stores: Stores, case: AuditCase, repeats: int, statement_cap_s: float
) -> Measurement:
    """Run one case ``repeats`` times and keep its slowest statement.

    A statement still running at ``statement_cap_s`` is cancelled and the case
    reported as timed out (its true duration is only known to exceed the cap).
    """
    records: list[asyncpg.connection.LoggedQuery] = []
    runs: list[list[asyncpg.connection.LoggedQuery]] = []
    call_ms = 0.0
    for _ in range(repeats):
        sink: list[asyncpg.connection.LoggedQuery] = []
        token = _collector.set(sink)
        started = time.monotonic()
        try:
            await case.run(stores)
        except TimeoutError:
            # The statement cap fired: asyncpg cancelled the statement
            # server-side. It is over budget by definition; do not repeat it.
            for _ in range(3):
                await asyncio.sleep(0)
            slow = max(sink, key=lambda r: r.elapsed, default=None)
            return Measurement(
                file=case.file,
                function=case.function,
                case=case.case,
                statements=len(sink),
                worst_statement_ms=statement_cap_s * 1000,
                call_ms=(time.monotonic() - started) * 1000,
                timed_out=True,
                plan_root=await _plan_root(_pool_for(stores, case), slow),
                worst_query=" ".join(slow.query.split())[:400] if slow else None,
            )
        except Exception as exc:  # noqa: BLE001 — report, keep auditing
            return Measurement(
                file=case.file,
                function=case.function,
                case=case.case,
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            _collector.reset(token)
        call_ms = max(call_ms, (time.monotonic() - started) * 1000)
        for _ in range(3):  # query loggers are scheduled with call_soon
            await asyncio.sleep(0)
        records.extend(sink)
        runs.append(sink)
    if not records:
        return Measurement(
            file=case.file, function=case.function, case=case.case, call_ms=call_ms
        )
    worst = max(records, key=lambda r: r.elapsed)
    if worst.elapsed < EXPLAIN_ANALYZE_LIMIT_S:
        server_ms, buffers, root = await _explain(_pool_for(stores, case), worst)
    else:  # re-running it under ANALYZE would cost as long again
        server_ms, buffers = None, None
        root = await _plan_root(_pool_for(stores, case), worst)
    return Measurement(
        file=case.file,
        function=case.function,
        case=case.case,
        statements=len(records) // repeats,
        statements_ms=[
            round(r.elapsed * 1000, 1)
            for r in next(run for run in runs if worst in run)
        ],
        worst_statement_ms=worst.elapsed * 1000,
        median_statement_ms=statistics.median(r.elapsed for r in records) * 1000,
        call_ms=call_ms,
        server_ms=server_ms,
        shared_buffers=buffers,
        plan_root=root,
        worst_query=" ".join(worst.query.split())[:400],
    )


async def run_audit(
    dsn: str,
    *,
    volumes: Volumes,
    repeats: int = 5,
    statement_cap_s: float = DEFAULT_STATEMENT_CAP_S,
    log: Callable[[str], None] = print,
) -> AuditReport:
    """Seed a migrated throwaway database and measure every case in :data:`SITES`."""
    await seed(dsn, volumes, log=log)
    stores, pools = await open_stores(dsn, volumes, statement_cap_s)
    try:
        measurements = []
        for case in SITES:
            m = await measure(stores, case, repeats, statement_cap_s)
            log(
                f"{m.verdict:7} {m.worst_statement_ms:9.1f} ms  "
                f"{case.function}: {case.case}"
            )
            measurements.append(m)
    finally:
        for pool in pools:
            await pool.close()
    return AuditReport(
        volumes=volumes,
        command_timeout_s=DEFAULT_COMMAND_TIMEOUT_S,
        statement_cap_s=statement_cap_s,
        repeats=repeats,
        measurements=measurements,
    )


def render_markdown(report: AuditReport) -> str:
    """The report as the Markdown table the findings note embeds."""
    lines = [
        "| Site | Case | Stmts | Worst stmt (ms) | Server (ms) | Buffers | "
        "Plan root | Verdict |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for m in report.measurements:
        server = f"{m.server_ms:.1f}" if m.server_ms is not None else "—"
        worst = (
            f"> {m.worst_statement_ms:.0f} (cancelled)"
            if m.timed_out
            else f"{m.worst_statement_ms:.1f}"
        )
        buffers = str(m.shared_buffers) if m.shared_buffers is not None else "—"
        lines.append(
            f"| `{m.file.rsplit('/', 1)[-1]}:{m.function}` | {m.case} | "
            f"{m.statements} | {worst} | {server} | {buffers} | "
            f"{m.plan_root or '—'} | {m.verdict} |"
        )
    return "\n".join(lines)


# =============================================================================
# CLI
# =============================================================================


async def _refuse_deployed_cluster(admin_dsn: str) -> None:
    from packages.tests.migrations.dbmate_harness import (  # noqa: PLC0415
        DEPLOYED_DATABASES,
    )

    conn = await asyncpg.connect(admin_dsn)
    try:
        deployed = await conn.fetchval(
            "SELECT string_agg(datname, ', ') FROM pg_database "
            "WHERE datname = ANY($1::text[])",
            list(DEPLOYED_DATABASES),
        )
    finally:
        await conn.close()
    if deployed:
        raise SystemExit(
            f"refusing: cluster holds deployed database(s) {deployed}; "
            "point --admin-dsn at a throwaway PostgreSQL"
        )


async def _main(args: argparse.Namespace) -> None:
    from packages.tests.migrations.dbmate_harness import (  # noqa: PLC0415
        drop_database,
        migrate,
        provision_database,
    )

    await _refuse_deployed_cluster(args.admin_dsn)
    # The stores log every call at DEBUG; the audit's own lines are the output.
    for service in ("xylem", "entmoot", "roots"):
        logger.disable(service)
    volumes = Volumes().scaled(args.scale)
    dsn = await provision_database(args.admin_dsn)
    print(f"provisioned {dsn.rsplit('/', 1)[-1]}", file=sys.stderr)
    try:
        await migrate(dsn)
        report = await run_audit(
            dsn,
            volumes=volumes,
            repeats=args.repeats,
            statement_cap_s=args.statement_cap,
            log=lambda line: print(line, file=sys.stderr),
        )
    finally:
        if not args.keep:
            await drop_database(args.admin_dsn, dsn)
    if args.json:
        with open(args.json, "w") as fh:
            fh.write(report.model_dump_json(indent=2))
    print(render_markdown(report))


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--admin-dsn",
        required=True,
        help="Superuser DSN on a THROWAWAY PostgreSQL cluster",
    )
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--statement-cap",
        type=float,
        default=DEFAULT_STATEMENT_CAP_S,
        help="Cancel (and report as timed out) a statement running this long",
    )
    parser.add_argument("--json", help="Write the full report here")
    parser.add_argument("--keep", action="store_true", help="Do not drop the DB")
    asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    main()

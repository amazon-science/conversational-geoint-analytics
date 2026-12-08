"""PostgreSQL lineage store.

Implements the LineageStore port: writes tool invocations and dataset
edges atomically, and traverses the invocation-mediated junction table
to build lineage graphs.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

from fangorn.xylem.domain.exceptions import LineageBusyError
from fangorn.xylem.domain.interfaces import LineageStore
from fangorn.xylem.domain.models.lineage import (
    INVOCATION_COMPLETE,
    InvocationRow,
    LineageEdgeRow,
)

#: Lineage traversals allowed to hold a pool connection at once, per process.
#: Two of the default ten connections; the rest stay free for the gateway
#: registry and the metadata store, which share the pool.
DEFAULT_MAX_CONCURRENT_TRAVERSALS = 2

#: How long a traversal waits for a slot before it is refused (503).
DEFAULT_TRAVERSAL_WAIT_S = 2.0


class PostgresLineageStore(LineageStore):
    """LineageStore backed by the tool_invocations + dataset_lineage tables."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        max_concurrent_traversals: int = DEFAULT_MAX_CONCURRENT_TRAVERSALS,
        traversal_wait_seconds: float = DEFAULT_TRAVERSAL_WAIT_S,
    ):
        """Initialize the store over an injected pool.

        Args:
            pool: The shared xylem-schema pool (see
                ``XylemResources._create_postgres_pool``). Its 10 s default
                command timeout applies here too: the command-timeout audit
                (``docs/investigations/db-command-timeout-audit.md``) flagged
                ``get_lineage_for_dataset`` as exceeding it on a busy graph and
                prescribed a rewrite, not a per-call override, so a slow
                traversal fails fast and the REST route answers 504.
            max_concurrent_traversals: Cap on ``get_lineage_for_dataset`` calls
                holding a connection at once. A traversal can hold one for up
                to two command timeouts, and the pool is shared with every
                gateway tool call, whose ``acquire()`` has no timeout; without
                the cap a handful of lineage panels could take every connection
                and stall unrelated tool invocations behind them.
            traversal_wait_seconds: How long a traversal waits for a slot
                before :class:`LineageBusyError` refuses it.
        """
        if max_concurrent_traversals < 1:
            raise ValueError("max_concurrent_traversals must be at least 1")
        self._pool = pool
        self._traversal_slots = asyncio.Semaphore(max_concurrent_traversals)
        self._traversal_wait = traversal_wait_seconds

    async def record_invocation(
        self,
        workspace_id: str,
        invocation_id: str,
        execution_id: str | None,
        server_id: str,
        tool_name: str,
        input_dataset_ids: list[str],
        output_dataset_ids: list[str],
        arguments: dict | None = None,
        status: str = INVOCATION_COMPLETE,
        read_dataset_ids: list[str] | None = None,
    ) -> None:
        """Record a tool invocation, its dataset edges, and its reads atomically.

        Edges and reads reference ``dataset_metadata`` by
        ``(dataset_workspace_id, dataset_id)`` with ``ON DELETE CASCADE``
        (``20261026001402``). Each dataset id is resolved against the writing
        workspace's catalogue here, the only workspace a call reads, and an id
        it does not hold (an input inferred from an argument that never named a
        dataset) is skipped. Inserting it would violate the FK and roll
        back the whole invocation, losing the call's audit row.

        Relies on the pool's jsonb codec (``fangorn.heartwood.db.register_jsonb_codec``,
        installed by :func:`fangorn.heartwood.db.build_pool`, which ``XylemResources``
        uses to build the shared pool) to encode ``arguments``.
        """
        # One workspace since readable workspaces were retired; the SQL keeps
        # its search-list shape.
        search_workspaces = [workspace_id]

        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO tool_invocations
                       (id, workspace_id, execution_id, server_id, tool_name,
                        arguments, status, completed_at)
                       VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, NOW())
                       ON CONFLICT (workspace_id, id) DO UPDATE SET
                           status = EXCLUDED.status,
                           arguments = COALESCE(EXCLUDED.arguments, tool_invocations.arguments),
                           completed_at = EXCLUDED.completed_at""",
                    invocation_id,
                    workspace_id,
                    execution_id,
                    server_id,
                    tool_name,
                    arguments or None,
                    status,
                )

                edges = [
                    (workspace_id, invocation_id, ds_id, "input", search_workspaces)
                    for ds_id in input_dataset_ids
                ]
                edges += [
                    (workspace_id, invocation_id, ds_id, "output", search_workspaces)
                    for ds_id in output_dataset_ids
                ]

                # The SELECT yields the dataset's home workspace (first match in
                # search order) or no row at all, which skips the edge.
                if edges:
                    await conn.executemany(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                        """INSERT INTO dataset_lineage
                           (workspace_id, invocation_id, dataset_id, direction,
                            dataset_workspace_id)
                           SELECT $1::varchar, $2::varchar, $3::varchar,
                                  $4::varchar, m.workspace_id
                           FROM dataset_metadata m
                           WHERE m.dataset_id = $3::varchar
                             AND m.workspace_id = ANY($5::varchar[])
                           ORDER BY array_position($5::varchar[], m.workspace_id)
                           LIMIT 1
                           ON CONFLICT DO NOTHING""",
                        edges,
                    )

                reads = [
                    (workspace_id, invocation_id, ds_id, search_workspaces)
                    for ds_id in (read_dataset_ids or [])
                ]
                if reads:
                    await conn.executemany(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                        """INSERT INTO dataset_reads
                           (workspace_id, invocation_id, dataset_id,
                            dataset_workspace_id)
                           SELECT $1::varchar, $2::varchar, $3::varchar,
                                  m.workspace_id
                           FROM dataset_metadata m
                           WHERE m.dataset_id = $3::varchar
                             AND m.workspace_id = ANY($4::varchar[])
                           ORDER BY array_position($4::varchar[], m.workspace_id)
                           LIMIT 1
                           ON CONFLICT DO NOTHING""",
                        reads,
                    )

    async def get_read_dataset_ids(
        self,
        workspace_ids: list[str],
        execution_ids: list[str],
    ) -> list[str]:
        """Objects whose data those executions' calls actually handed back.

        Ordered by when the read happened, so across calls a caller sees them in
        the order the analysis pulled them. Reads written in one transaction
        share ``created_at`` (it defaults to NOW()), so within a single call the
        tiebreak falls back to ``dataset_id``.
        """
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT dr.dataset_id
                   FROM dataset_reads dr
                   JOIN tool_invocations ti
                     ON ti.workspace_id = dr.workspace_id AND ti.id = dr.invocation_id
                   WHERE dr.workspace_id = ANY($1)
                     AND ti.execution_id = ANY($2)
                   ORDER BY dr.created_at, dr.dataset_id""",
                workspace_ids,
                execution_ids,
            )
        return [row["dataset_id"] for row in rows]

    async def producing_invocation_id(
        self,
        workspace_ids: list[str],
        dataset_id: str,
    ) -> str | None:
        """Id of the most recent invocation recorded as producing a dataset.

        A dataset can have several producers over its life (an artifact that was
        saved and later updated), so the newest write wins — it is the call that
        produced the current content. The id breaks a timestamp tie so the pick
        is deterministic.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT dl.invocation_id
                   FROM dataset_lineage dl
                   JOIN tool_invocations ti
                     ON ti.workspace_id = dl.workspace_id AND ti.id = dl.invocation_id
                   WHERE dl.workspace_id = ANY($1)
                     AND dl.dataset_id = $2
                     AND dl.direction = 'output'
                   ORDER BY COALESCE(ti.completed_at, ti.started_at) DESC,
                            dl.invocation_id DESC
                   LIMIT 1""",
                workspace_ids,
                dataset_id,
            )
        return row["invocation_id"] if row else None

    async def get_lineage_for_dataset(
        self,
        workspace_ids: list[str],
        dataset_id: str,
        direction: str = "both",
        depth: int = 10,
    ) -> tuple[list[InvocationRow], list[LineageEdgeRow]]:
        """Traverse the lineage graph centered on a dataset.

        Returns all invocations and edges reachable within depth hops.
        Tracks both datasets AND invocations on the path to avoid
        pulling in unrelated edges from shared datasets.

        Raises:
            LineageBusyError: Every traversal slot stayed taken for the wait.
        """
        traversal_query = """
            WITH RECURSIVE lineage_path(dataset_id, invocation_id, depth) AS (
                -- Seed: the starting dataset (no invocation yet)
                SELECT $2::varchar, NULL::varchar, 0

                UNION

                -- Walk through invocations to reach connected datasets
                SELECT
                    other_edge.dataset_id,
                    seed_edge.invocation_id,
                    lp.depth + 1
                FROM lineage_path lp
                JOIN dataset_lineage seed_edge
                    ON seed_edge.dataset_id = lp.dataset_id
                    AND seed_edge.workspace_id = ANY($1)
                JOIN dataset_lineage other_edge
                    ON other_edge.invocation_id = seed_edge.invocation_id
                    AND other_edge.workspace_id = seed_edge.workspace_id
                    AND other_edge.dataset_id != lp.dataset_id
                WHERE lp.depth < $3
                  AND (
                    ($4 = 'both')
                    OR ($4 = 'ancestors'
                        AND seed_edge.direction = 'output'
                        AND other_edge.direction = 'input')
                    OR ($4 = 'descendants'
                        AND seed_edge.direction = 'input'
                        AND other_edge.direction = 'output')
                  )
            )
            SELECT DISTINCT dataset_id, invocation_id FROM lineage_path
        """

        async with self._traversal_slot(), self._pool.acquire() as conn:
            path_rows = await conn.fetch(
                traversal_query, workspace_ids, dataset_id, depth, direction
            )

            reachable_ids = list({r["dataset_id"] for r in path_rows})

            if not reachable_ids:
                return [], []

            # Find all invocations connected to reachable datasets ON the path:
            # - invocations that produced reachable datasets (output edges)
            # - invocations traversed during the walk (from the CTE)
            path_invocation_ids = list({
                r["invocation_id"] for r in path_rows if r["invocation_id"]
            })

            # Also include invocations that produced any reachable dataset
            # (handles leaf invocations with no inputs that the CTE can't reach)
            producer_rows = await conn.fetch(
                """SELECT DISTINCT invocation_id FROM dataset_lineage
                   WHERE workspace_id = ANY($1)
                     AND dataset_id = ANY($2)
                     AND direction = 'output'""",
                workspace_ids,
                reachable_ids,
            )
            all_invocation_ids = list(
                set(path_invocation_ids) | {r["invocation_id"] for r in producer_rows}
            )

            if not all_invocation_ids:
                return [], []

            edge_rows = await conn.fetch(
                """SELECT workspace_id, invocation_id, dataset_id, direction
                   FROM dataset_lineage
                   WHERE workspace_id = ANY($1)
                     AND invocation_id = ANY($2)
                     AND dataset_id = ANY($3)""",
                workspace_ids,
                all_invocation_ids,
                reachable_ids,
            )

            inv_rows = await conn.fetch(
                """SELECT id, workspace_id, execution_id, server_id, tool_name,
                          arguments, status, started_at, completed_at
                   FROM tool_invocations
                   WHERE workspace_id = ANY($1)
                     AND id = ANY($2)""",
                workspace_ids,
                all_invocation_ids,
            )

        return self._to_invocations(inv_rows), self._to_edges(edge_rows)

    @asynccontextmanager
    async def _traversal_slot(self) -> AsyncIterator[None]:
        """Hold one of the traversal slots, or refuse once the wait runs out.

        Raises:
            LineageBusyError: Every slot stayed taken for the wait.
        """
        try:
            async with asyncio.timeout(self._traversal_wait):
                await self._traversal_slots.acquire()
        except TimeoutError:
            raise LineageBusyError() from None
        try:
            yield
        finally:
            self._traversal_slots.release()

    async def get_invocations_for_execution(
        self,
        workspace_ids: list[str],
        execution_ids: list[str],
    ) -> tuple[list[InvocationRow], list[LineageEdgeRow]]:
        """Get all invocations and edges for one or more executions.

        Backs the execution/timeline graph (``LineageService.get_execution_graph``).
        Takes a LIST for flexibility, though the sole caller passes a single
        ``[execution_id]``.
        """
        async with self._pool.acquire() as conn:
            inv_rows = await conn.fetch(
                """SELECT id, workspace_id, execution_id, server_id, tool_name,
                          arguments, status, started_at, completed_at
                   FROM tool_invocations
                   WHERE workspace_id = ANY($1)
                     AND execution_id = ANY($2)
                   ORDER BY started_at""",
                workspace_ids,
                execution_ids,
            )

            if not inv_rows:
                return [], []

            invocation_ids = [r["id"] for r in inv_rows]

            # Order edges by the producing invocation's start time (then a stable
            # tiebreak) so the execution-graph assembly downstream lays out nodes
            # and edges deterministically across query runs rather than at the
            # mercy of DB row-return order.
            edge_rows = await conn.fetch(
                """SELECT dl.workspace_id, dl.invocation_id, dl.dataset_id,
                          dl.direction
                   FROM dataset_lineage dl
                   JOIN tool_invocations ti
                     ON ti.workspace_id = dl.workspace_id AND ti.id = dl.invocation_id
                   WHERE dl.workspace_id = ANY($1)
                     AND dl.invocation_id = ANY($2)
                   ORDER BY ti.started_at, dl.direction, dl.dataset_id""",
                workspace_ids,
                invocation_ids,
            )

        return self._to_invocations(inv_rows), self._to_edges(edge_rows)

    @staticmethod
    def _to_invocations(rows) -> list[InvocationRow]:
        return [
            InvocationRow(
                id=r["id"],
                workspace_id=r["workspace_id"],
                execution_id=r["execution_id"],
                server_id=r["server_id"],
                tool_name=r["tool_name"],
                arguments=r["arguments"] if r["arguments"] else None,
                status=r["status"],
                started_at=r["started_at"],
                completed_at=r["completed_at"],
            )
            for r in rows
        ]

    @staticmethod
    def _to_edges(rows) -> list[LineageEdgeRow]:
        return [
            LineageEdgeRow(
                workspace_id=r["workspace_id"],
                invocation_id=r["invocation_id"],
                dataset_id=r["dataset_id"],
                direction=r["direction"],
            )
            for r in rows
        ]


__all__ = ["PostgresLineageStore"]

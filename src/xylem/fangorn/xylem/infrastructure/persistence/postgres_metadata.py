"""PostgreSQL implementation of WorkspaceMetadataStore."""

from collections.abc import Callable, Coroutine
from typing import Any

import asyncpg

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import DatasetStatusUpdate
from fangorn.heartwood.models.annotation import Annotation, AnnotationPatch
from fangorn.xylem.domain.interfaces import WorkspaceMetadataStore
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.utils.pagination import KeysetKey

_SPLIT_TERMS_SQL = "xylem.split_search_terms"


class PostgresMetadataStore(WorkspaceMetadataStore):
    """PostgreSQL implementation of WorkspaceMetadataStore protocol.

    Uses asyncpg for efficient async database access with connection pooling.
    Stores dataset metadata in a table with workspace_id and dataset_id as
    composite primary key.

    Table Schema:
        workspace_id VARCHAR(255) NOT NULL
        dataset_id VARCHAR(255) NOT NULL
        metadata JSONB NOT NULL
        created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
        status TEXT          GENERATED ALWAYS AS (metadata->>'status') STORED
        data_expired BOOLEAN GENERATED ALWAYS AS (<metadata data_expired>) STORED
        source TEXT          GENERATED ALWAYS AS (metadata->>'source') STORED
        structure TEXT       GENERATED ALWAYS AS (metadata->>'structure') STORED
        PRIMARY KEY (workspace_id, dataset_id)

    Single source of truth: the ``metadata`` blob is authoritative. The four
    filter columns (20261026001301) are derived from it by PostgreSQL on every
    INSERT/UPDATE of the blob, so the write path (``_write_meta``,
    ``put_dataset``) writes only the blob and the columns cannot drift from it —
    PostgreSQL rejects a direct write to them. Reads deserialize the blob; every
    WHERE predicate filters on the columns, which the indexes serve.
    """

    def __init__(self, pool: asyncpg.Pool):
        """Initialize PostgresMetadataStore over an injected pool.

        Args:
            pool: The xylem-schema pool, built once by
                ``fangorn.xylem.api.resources.XylemResources`` through
                :func:`fangorn.heartwood.db.build_pool` (``search_path=xylem``, the
                shared jsonb codec and the 10 s command timeout). It is shared
                with :class:`PostgresServerRegistry` and
                :class:`PostgresLineageStore`: the command-timeout audit
                (``docs/investigations/db-command-timeout-audit.md``, "#18")
                found no ``max_size`` or timeout difference between metadata
                (hot) and registry (cold) traffic that would justify two
                pools. No statement here overrides the default timeout. The
                caller owns the pool's lifecycle.
        """
        self._pool = pool

    async def initialize(self) -> None:
        """No-op: the injected pool is created by its owner."""

    async def close(self) -> None:
        """No-op: the pool's owner closes it, after every store sharing it."""

    @property
    def pool(self) -> asyncpg.Pool:
        """The injected connection pool."""
        return self._pool

    def _ensure_pool(self) -> asyncpg.Pool:
        return self.pool

    # SQL fragment (no params) that hides expired + EMPTY datasets, pushing the
    # predicate the catalogue used to apply in Python into SQL so hidden rows
    # are never fetched. Text-identical to the predicates of the partial indexes
    # idx_dataset_metadata_visible (20261026001301) and
    # idx_dataset_metadata_search_visible (20261114000001), so the planner can
    # use them: change all three together.
    # `IS DISTINCT FROM`: a legacy blob without a status yields a NULL column,
    # and `NULL <> 'empty'` would drop it.
    _VISIBLE_ONLY_SQL = "NOT data_expired AND status IS DISTINCT FROM 'empty'"

    @staticmethod
    def _parse_row(row: asyncpg.Record) -> WorkspaceObjectMeta:
        """Deserialize a dataset_metadata row into a WorkspaceObjectMeta."""
        return WorkspaceObjectMeta(**row["metadata"])

    @staticmethod
    async def _write_meta(
        conn: asyncpg.Connection, workspace_id: str, meta: WorkspaceObjectMeta
    ) -> None:
        """Write metadata back within an existing transaction/connection."""
        await conn.execute(
            "INSERT INTO dataset_metadata (workspace_id, dataset_id, metadata) "
            "VALUES ($1, $2, $3::jsonb) "
            "ON CONFLICT (workspace_id, dataset_id) "
            "DO UPDATE SET metadata = EXCLUDED.metadata, updated_at = NOW()",
            workspace_id,
            meta.id,
            meta.model_dump(by_alias=True),
        )

    async def atomic_update(
        self,
        workspace_id: str,
        dataset_id: str,
        mutate: Callable[
            [WorkspaceObjectMeta], Coroutine[Any, Any, WorkspaceObjectMeta]
        ],
    ) -> WorkspaceObjectMeta | None:
        """Read-modify-write a dataset row under FOR UPDATE lock.

        Args:
            workspace_id: The workspace identifier.
            dataset_id: The dataset identifier.
            mutate: Async callable that receives the locked metadata and returns
                the modified version to be persisted.

        Returns:
            The updated metadata, or None if the dataset was not found.
        """
        pool = self._ensure_pool()

        async with pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT metadata FROM dataset_metadata "
                    "WHERE workspace_id = $1 AND dataset_id = $2 FOR UPDATE",
                    workspace_id,
                    dataset_id,
                )
                if row is None:
                    return None

                meta = self._parse_row(row)
                meta = await mutate(meta)
                await self._write_meta(conn, workspace_id, meta)

        return meta

    @classmethod
    def _filters(
        cls,
        workspace_ids: list[str],
        include_hidden: bool,
        source: str | None,
        structure: str | None,
    ) -> tuple[list[str], list]:
        """Build the shared WHERE fragments and their bound parameters.

        The single-workspace case gets plain equality rather than `= ANY`, which
        is not cosmetic: `= ANY` plans as a bitmap scan, and a bitmap scan cannot
        preserve index order, so the planner falls back to sorting every matching
        row before applying LIMIT. Measured on 20k rows, one page: equality is an
        ordered index scan that stops at the page (4 buffers, 0.2 ms); `= ANY`
        sorts 11k rows first (539 buffers, 9.0 ms).
        """
        params: list = []
        if len(workspace_ids) == 1:
            where = ["workspace_id = $1"]
            params.append(workspace_ids[0])
        else:
            where = ["workspace_id = ANY($1::text[])"]
            params.append(workspace_ids)
        if not include_hidden:
            where.append(cls._VISIBLE_ONLY_SQL)
        if source is not None:
            params.append(source)
            where.append(f"source = ${len(params)}")
        if structure is not None:
            params.append(structure)
            where.append(f"structure = ${len(params)}")
        return where, params

    async def _list(
        self,
        workspace_ids: list[str],
        *,
        limit: int | None,
        offset: int,
        include_hidden: bool,
        source: str | None = None,
        structure: str | None = None,
    ) -> list[WorkspaceObjectMeta]:
        """Shared, SQL-paginated dataset list across one or more workspaces.

        Pagination (LIMIT/OFFSET), the visibility filter, and the optional
        source/structure filters all run in SQL so cost scales with the page
        size, not the workspace size. Filtering in SQL also
        keeps pagination correct — filtering in Python after a paged fetch would
        return fewer than `limit` rows per page.

        `dataset_id` breaks ties on `created_at`, which defaults to NOW() and so
        is shared across a burst of writes. Without it the sort is not a total
        order and paging can repeat or skip rows even with no concurrent writes.
        """
        if not workspace_ids:
            return []

        pool = self._ensure_pool()
        where, params = self._filters(workspace_ids, include_hidden, source, structure)

        clause = f"""
            SELECT metadata FROM dataset_metadata
            WHERE {" AND ".join(where)}
            ORDER BY created_at DESC, dataset_id DESC
        """  # nosec B608 -- where fragments are static; only $N params bind values
        if limit is not None:
            params.append(limit)
            clause += f" LIMIT ${len(params)}"
        if offset:
            params.append(offset)
            clause += f" OFFSET ${len(params)}"

        async with pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            rows = await conn.fetch(clause, *params)

        return [self._parse_row(row) for row in rows]

    @classmethod
    def keyset_query(
        cls,
        workspace_ids: list[str],
        *,
        limit: int,
        after: KeysetKey | None = None,
        include_hidden: bool = False,
        source: str | None = None,
        structure: str | None = None,
    ) -> tuple[str, list]:
        """The keyset page query and its bound parameters.

        Public so a test can EXPLAIN the query that actually ships — asserting
        the plan against a hand-copied lookalike would not catch a regression
        here, and the plan is the whole point of the covering index.
        """
        where, params = cls._filters(workspace_ids, include_hidden, source, structure)
        if after is not None:
            created_at, row_id = after
            params.extend([created_at, row_id])
            where.append(
                f"(created_at, dataset_id) < (${len(params) - 1}, ${len(params)})"
            )

        # One row beyond the page detects "more" without counting the workspace.
        params.append(limit + 1)
        clause = f"""
            SELECT metadata, created_at, dataset_id FROM dataset_metadata
            WHERE {" AND ".join(where)}
            ORDER BY created_at DESC, dataset_id DESC
            LIMIT ${len(params)}
        """  # nosec B608 -- where fragments are static; only $N params bind values
        return clause, params

    async def list_datasets_keyset(
        self,
        workspace_ids: list[str],
        *,
        limit: int,
        after: KeysetKey | None = None,
        include_hidden: bool = False,
        source: str | None = None,
        structure: str | None = None,
    ) -> tuple[list[WorkspaceObjectMeta], KeysetKey | None]:
        """One page of datasets, seeking past `after` instead of skipping rows.

        The key rides the `created_at` *column*, not `metadata->>'created_at'` —
        the latter is a separate, second-granularity value that does not match
        the sort. Returns the page plus the key to resume from, which is set
        only when further rows exist, so callers get `has_more` for free without
        a second count query.

        Cost is O(page) for a single workspace: an ordered index scan that stops
        once the page is full. Reading across several workspaces still sorts the
        matching rows, because `= ANY` cannot be traversed in index order —
        measured at ~9 ms per page over 20k rows, so it is server CPU rather than
        anything a client waits on.
        """
        if not workspace_ids:
            return [], None

        pool = self._ensure_pool()
        clause, params = self.keyset_query(
            workspace_ids,
            limit=limit,
            after=after,
            include_hidden=include_hidden,
            source=source,
            structure=structure,
        )

        async with pool.acquire() as conn:
            rows = await conn.fetch(clause, *params)

        has_more = len(rows) > limit
        page = rows[:limit]
        next_key = (
            (page[-1]["created_at"], page[-1]["dataset_id"])
            if has_more and page
            else None
        )
        logger.debug(
            f"Listed {len(page)} datasets across {len(workspace_ids)} workspaces "
            f"(limit={limit}, after={after}, has_more={has_more})"
        )
        return [self._parse_row(row) for row in page], next_key

    async def list_datasets(
        self,
        workspace_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        include_hidden: bool = False,
        source: str | None = None,
        structure: str | None = None,
    ) -> list[WorkspaceObjectMeta]:
        """List datasets in a workspace, most recent first (SQL-paginated)."""
        datasets = await self._list(
            [workspace_id],
            limit=limit,
            offset=offset,
            include_hidden=include_hidden,
            source=source,
            structure=structure,
        )
        logger.debug(
            f"Listed {len(datasets)} datasets for workspace {workspace_id} "
            f"(limit={limit}, offset={offset})"
        )
        return datasets

    async def count_datasets(
        self,
        workspace_ids: list[str],
        *,
        include_hidden: bool = False,
    ) -> int:
        """Count datasets across workspaces without fetching rows."""
        if not workspace_ids:
            return 0

        pool = self._ensure_pool()
        # The same fragments the listings use, so a count can never disagree
        # with the pages it totals.
        where, params = self._filters(workspace_ids, include_hidden, None, None)

        query = f"""
            SELECT count(*) FROM dataset_metadata
            WHERE {" AND ".join(where)}
        """  # nosec B608 -- where fragments are static; only $1 binds values

        async with pool.acquire() as conn:
            return (
                await conn.fetchval(query, *params) or 0
            )  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli

    async def list_stale_dataset_ids(
        self, older_than_days: int, limit: int = 1000
    ) -> list[tuple[str, str]]:
        """List ``(workspace_id, dataset_id)`` for datasets older than a cutoff.

        Used by the tool-result GC sweep. Returns only the
        identifiers — the caller deletes each through the catalogue's
        ``delete()`` so the S3 blob is removed too (a raw SQL
        ``DELETE FROM dataset_metadata`` would orphan the S3 object).

        Args:
            older_than_days: Only return datasets created strictly before
                ``now - older_than_days``.
            limit: Cap the batch size so one sweep can't pull an unbounded set.

        Returns:
            List of ``(workspace_id, dataset_id)`` tuples, oldest first.
        """
        pool = self._ensure_pool()

        query = """
            SELECT workspace_id, dataset_id FROM dataset_metadata
            WHERE created_at < NOW() - make_interval(days => $1)
            ORDER BY created_at ASC
            LIMIT $2
        """

        async with pool.acquire() as conn:
            rows = await conn.fetch(query, older_than_days, limit)

        pairs = [(row["workspace_id"], row["dataset_id"]) for row in rows]
        logger.debug(
            f"Found {len(pairs)} datasets older than {older_than_days}d "
            f"(limit {limit}) for GC"
        )
        return pairs

    async def get_dataset(
        self, workspace_id: str, dataset_id: str
    ) -> WorkspaceObjectMeta | None:
        """Get metadata for a specific dataset.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The dataset identifier

        Returns:
            Dataset metadata or None if not found
        """
        pool = self._ensure_pool()

        query = """
            SELECT metadata FROM dataset_metadata
            WHERE workspace_id = $1 AND dataset_id = $2
        """

        async with pool.acquire() as conn:
            row = await conn.fetchrow(query, workspace_id, dataset_id)

        if row is None:
            logger.debug(
                f"Dataset not found: workspace={workspace_id}, dataset={dataset_id}"
            )
            return None

        logger.debug(f"Retrieved dataset {dataset_id} from workspace {workspace_id}")
        return WorkspaceObjectMeta(**row["metadata"])

    async def get_datasets_by_ids(
        self, workspace_ids: list[str], dataset_ids: list[str]
    ) -> list[WorkspaceObjectMeta]:
        """Fetch metadata for specific datasets by ID across workspaces.

        Uses PK index scan — efficient even for large workspaces.

        Args:
            workspace_ids: Workspaces to search
            dataset_ids: Specific dataset IDs to fetch

        Returns:
            List of found dataset metadata (missing IDs are silently skipped)
        """
        if not workspace_ids or not dataset_ids:
            return []

        pool = self._ensure_pool()

        query = """
            SELECT metadata FROM dataset_metadata
            WHERE workspace_id = ANY($1) AND dataset_id = ANY($2)
        """

        async with pool.acquire() as conn:
            rows = await conn.fetch(query, workspace_ids, dataset_ids)

        return [WorkspaceObjectMeta(**row["metadata"]) for row in rows]

    async def put_dataset(self, workspace_id: str, meta: WorkspaceObjectMeta) -> None:
        """Store dataset metadata using upsert.

        Args:
            workspace_id: The workspace identifier
            meta: Dataset metadata to store
        """
        pool = self._ensure_pool()

        query = """
            INSERT INTO dataset_metadata (workspace_id, dataset_id, metadata)
            VALUES ($1, $2, $3::jsonb)
            ON CONFLICT (workspace_id, dataset_id)
            DO UPDATE SET
                metadata = EXCLUDED.metadata,
                updated_at = NOW()
        """

        async with pool.acquire() as conn:
            await conn.execute(
                query, workspace_id, meta.id, meta.model_dump(by_alias=True)
            )

        logger.debug(f"Stored dataset {meta.id} in workspace {workspace_id}")

    async def delete_dataset(self, workspace_id: str, dataset_id: str) -> bool:
        """Delete dataset metadata.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The dataset identifier

        Returns:
            True if deleted, False if not found
        """
        pool = self._ensure_pool()

        query = """
            DELETE FROM dataset_metadata
            WHERE workspace_id = $1 AND dataset_id = $2
        """

        async with pool.acquire() as conn:
            result = await conn.execute(query, workspace_id, dataset_id)

        deleted = result == "DELETE 1"

        if deleted:
            logger.debug(f"Deleted dataset {dataset_id} from workspace {workspace_id}")
        else:
            logger.debug(
                f"Dataset not found for deletion: workspace={workspace_id}, "
                f"dataset={dataset_id}"
            )

        return deleted

    async def update_status(
        self,
        workspace_id: str,
        dataset_id: str,
        update: DatasetStatusUpdate,
    ) -> WorkspaceObjectMeta | None:
        """Update the status of a dataset atomically."""

        async def _apply(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            meta.apply_status_update(update)
            return meta

        result = await self.atomic_update(workspace_id, dataset_id, _apply)
        if result is None:
            logger.warning(
                f"Dataset not found for status update: "
                f"workspace={workspace_id}, dataset={dataset_id}"
            )
            return None

        logger.debug(
            f"Updated status for dataset {dataset_id} in workspace {workspace_id} "
            f"to {update.status.value}"
        )
        return result

    async def update_annotations(
        self,
        workspace_id: str,
        dataset_id: str,
        annotations: list[dict],
    ) -> WorkspaceObjectMeta | None:
        """Replace annotations on a dataset atomically."""

        async def _apply(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            meta.annotations = [Annotation(**a) for a in annotations]
            return meta

        result = await self.atomic_update(workspace_id, dataset_id, _apply)
        if result:
            logger.debug(
                f"Updated annotations for dataset {dataset_id} "
                f"in workspace {workspace_id} ({len(annotations)} annotations)"
            )
        return result

    async def merge_annotations(
        self,
        workspace_id: str,
        dataset_id: str,
        patches: list[AnnotationPatch],
    ) -> WorkspaceObjectMeta | None:
        """Atomically merge annotation patches into a dataset."""

        async def _apply(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            existing = meta.annotations or []
            by_kv = {(a.key, a.value): a.model_dump() for a in existing}
            for patch in patches:
                if patch.value is None:
                    by_kv = {kv: a for kv, a in by_kv.items() if kv[0] != patch.key}
                else:
                    by_kv[(patch.key, patch.value)] = {
                        "key": patch.key,
                        "value": patch.value,
                    }
            meta.annotations = [Annotation(**a) for a in by_kv.values()]
            return meta

        result = await self.atomic_update(workspace_id, dataset_id, _apply)
        if result:
            logger.debug(
                f"Merged annotations for dataset {dataset_id} "
                f"in workspace {workspace_id} ({len(patches)} ops)"
            )
        return result

    async def search_datasets(
        self,
        workspace_ids: list[str],
        query: str | None = None,
        dataset_type: str | None = None,
        source: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[tuple[WorkspaceObjectMeta, float]]:
        """Search datasets across multiple workspaces with full-text search.

        Uses the tsvector GIN index with AND-first/OR-fallback strategy
        (mirrors postgres_registry.search_tools pattern). When no query is
        provided, returns all matching datasets sorted by creation date.

        A title is indexed both verbatim and with the separators between its
        word characters split out ("IR-2026-0417.pdf"), so the query goes
        through the same ``xylem.split_search_terms`` the search_vector trigger
        calls. The rule lives only in the database, so the index and the query
        cannot disagree.

        SECURITY NOTE: All user inputs are parameterized via $N placeholders.
        No direct string interpolation of user-controlled values occurs.

        Args:
            workspace_ids: Workspaces to search across
            query: Full-text search query (optional, browse mode if None)
            dataset_type: Filter by dataset type (SPATIAL, TABULAR)
            source: Filter by data source
            limit: Maximum results
            offset: Pagination offset

        Returns:
            List of (WorkspaceObjectMeta, relevance_score) tuples, scores normalized 0-1
        """
        pool = self._ensure_pool()

        if not workspace_ids:
            return []

        conditions: list[str] = []
        params: list = []
        param_idx = 1

        # Workspace filter (always present)
        conditions.append(f"workspace_id = ANY(${param_idx}::text[])")
        params.append(workspace_ids)
        param_idx += 1

        conditions.append(self._VISIBLE_ONLY_SQL)

        if dataset_type is not None:
            conditions.append(f"structure = ${param_idx}")
            params.append(dataset_type)
            param_idx += 1

        if source is not None:
            conditions.append(f"source = ${param_idx}")
            params.append(source)
            param_idx += 1

        # websearch_to_tsquery uses AND (all terms must match) for precise
        # results. If AND returns nothing, fall back to OR (any term matches)
        # so compound queries like "satellite imagery coastal" still discover
        # relevant datasets.
        if query:
            tsquery_param_idx = param_idx
            params.append(query)
            param_idx += 1

            split_query = f"{_SPLIT_TERMS_SQL}(${tsquery_param_idx})"
            and_tsquery = f"websearch_to_tsquery('english', {split_query})"
            or_tsquery = (
                f"replace(plainto_tsquery('english', {split_query})"
                f"::text, '&', '|')::tsquery"
            )
            tsquery_strategies = [
                (and_tsquery, "AND"),
                (or_tsquery, "OR"),
            ]
        else:
            tsquery_strategies = [(None, None)]

        params.extend([limit, offset])
        limit_idx = param_idx
        offset_idx = param_idx + 1

        rows: list = []
        for tsquery_expr, strategy_name in tsquery_strategies:
            if tsquery_expr:
                fts_conditions = conditions + [f"search_vector @@ {tsquery_expr}"]
                # ts_rank, not ts_rank_cd: cover density costs ~80x more per
                # row on multi-word queries and every match is scored. The
                # tsquery is a scalar subquery so it is built once: asyncpg
                # prepares statements, and after five runs Postgres may switch
                # to a generic plan that rebuilds a bare one for every match.
                # The match predicate stays bare so the planner can estimate
                # its selectivity. Under a generic plan a quoted (phrase) query
                # still rebuilds it on each GIN recheck: ~49 ms instead of ~21
                # ms for 10k matches, so it is left as is.
                raw_rank_expr = f"ts_rank(search_vector, (SELECT {tsquery_expr}), 32)"
            else:
                fts_conditions = list(conditions)
                raw_rank_expr = "1.0"

            where_clause = (  # nosec B608 -- conditions use $N param placeholders, tsquery uses websearch_to_tsquery($N)
                f"WHERE {' AND '.join(fts_conditions)}" if fts_conditions else ""
            )

            if tsquery_expr:
                # Rank only the light columns, normalise against the max with a
                # window over the same pass, cut the page, and only then fetch
                # metadata for the page's rows. Carrying metadata through the
                # ranking step would spill every match to temp files and make
                # search cost grow with the workspace.
                sql = f"""
                    SELECT
                        d.metadata,
                        LEAST(p.raw_score / p.max_val, 1.0) AS relevance_score
                    FROM (
                        SELECT
                            workspace_id,
                            dataset_id,
                            created_at,
                            raw_score,
                            GREATEST(MAX(raw_score) OVER (), 0.0001) AS max_val
                        FROM (
                            SELECT
                                workspace_id,
                                dataset_id,
                                created_at,
                                {raw_rank_expr} AS raw_score
                            FROM dataset_metadata
                            {where_clause}
                        ) matches
                        ORDER BY raw_score DESC, created_at DESC, dataset_id DESC,
                            workspace_id DESC
                        LIMIT ${limit_idx} OFFSET ${offset_idx}
                    ) p
                    JOIN dataset_metadata d
                        ON d.workspace_id = p.workspace_id
                        AND d.dataset_id = p.dataset_id
                    ORDER BY p.raw_score DESC, p.created_at DESC, p.dataset_id DESC,
                        p.workspace_id DESC
                """  # nosec B608 -- rank/where fragments are static; values bind via $N
            else:
                sql = f"""
                    SELECT
                        metadata,
                        1.0 AS relevance_score
                    FROM dataset_metadata
                    {where_clause}
                    ORDER BY created_at DESC, dataset_id DESC, workspace_id DESC
                    LIMIT ${limit_idx} OFFSET ${offset_idx}
                """  # nosec B608

            async with pool.acquire() as conn:
                rows = await conn.fetch(sql, *params)

            if rows:
                break  # AND matched — use precise results

        results: list[tuple[WorkspaceObjectMeta, float]] = []
        for row in rows:
            meta = WorkspaceObjectMeta(**row["metadata"])
            results.append((meta, float(row["relevance_score"])))

        logger.debug(
            f"Search returned {len(results)} datasets across "
            f"{len(workspace_ids)} workspaces",
            query=query,
            dataset_type=dataset_type,
            source=source,
            limit=limit,
            offset=offset,
        )

        return results

"""PostgreSQL-backed server registry for MCP Gateway.

Provides persistent storage with full-text search capabilities for MCP server
registrations and tool definitions. Uses PostgreSQL's tsvector for efficient
tool discovery with relevance ranking.

Features:
- Full-text search across tool names, descriptions, and input schemas
- Relevance-based ranking with field weighting
- Pagination support for large tool sets
- Composite key (server_id, name) for deterministic tool identity
- MCP-compliant naming validation (server_id: no dots, tool_name: dots allowed)
- Automatic search vector updates via triggers
"""

from datetime import datetime, timezone
from enum import Enum

import asyncpg

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    AuthStrategy,
    HealthStatus,
    ServerRegistration,
    ToolAnnotations,
    ToolDefinition,
    ToolOverride,
    ToolSearchResult,
    TransportType,
)
from fangorn.heartwood.utils import validate_server_id, validate_tool_name
from fangorn.xylem.domain.interfaces import (
    UPDATABLE_SERVER_FIELDS,
    EmbeddingProvider,
    ServerRegistry,
)

#: The ``mcp_servers`` columns every joined tool+server projection selects,
#: named as ``_row_to_server`` reads them. One fragment for all four joined
#: queries (enumerate, ranked and browse search, semantic blend): hand-kept
#: copies are how a server column fell out of all of them at once.
_JOINED_SERVER_COLUMNS = (
    "s.id, s.name, s.endpoint, s.transport, s.tool_group, "
    "s.heartbeat_enabled, s.heartbeat_interval_seconds, s.auth_config, "
    "s.auth_strategy, s.user_identity_header, s.metadata, s.health_status, "
    "s.consecutive_failures, s.registered_at, s.last_seen"
)


def _encode_server_value(field: str, value: object) -> object:
    """Encode one server field for binding as a query parameter.

    Every updatable field's name is also its column name in ``mcp_servers``.
    The jsonb ones (``auth_config``, ``metadata``) bind as Python values — the
    pool's codec encodes them.

    ``auth_config`` binds "no auth config" as NULL whether it arrives as
    ``None`` or ``{}``. ``put_server`` encodes it here too, so the column holds
    one representation of "none" whichever path wrote it, and the mappers read
    NULL and a stored ``{}`` alike as ``None`` — the model's default.
    """
    if field == "auth_config":
        return value or None
    if isinstance(value, Enum):
        return value.value
    return value


#: The ``mcp_tools`` columns a tool row maps from (``_row_to_tool`` and the
#: curation mappers). ``embedding`` is deliberately absent: the pool's jsonb
#: codec would decode every row's 1,024-float vector on the event loop only for
#: the mapper to drop it (~300 ms for 5,000 tools). Only ``_blend_semantic``,
#: which scores it, selects ``embedding``.
_TOOL_COLUMNS = (
    "server_id, name, title, description, input_schema, output_schema, "
    "read_only_hint, destructive_hint, idempotent_hint, open_world_hint, "
    "capabilities, workspace_id, indexed_at, override_definition"
)


def _hidden_exclusion(alias: str = "") -> str:
    """SQL excluding tools withheld by curation, for an optional table alias.

    One definition, three callers (``list_tools``, ``count_tools_by_server``,
    ``_build_search_filters``). The semantic reached those paths by three
    verbatim copies, while the test constant pinned only the aliased one — so
    changing what "withheld" means needed three edits and was asserted in one.

    Reads ``hidden``, a STORED generated column PostgreSQL derives from
    ``override_definition`` (20261026001302): the JSONB document stays the source
    of truth, and the column is what an index can serve. ``NOT hidden`` is
    text-identical to the predicate of the partial index
    ``idx_mcp_tools_visible_server``, which is what lets the planner use it; the
    column is declared NOT NULL, so no row can read as NULL and drop out. A
    NULL-safe ``hidden IS NOT TRUE`` would not imply that predicate.
    """
    prefix = f"{alias}." if alias else ""
    return f"(NOT {prefix}hidden)"


class PostgresServerRegistry(ServerRegistry):
    """PostgreSQL-backed server registry with full-text search.

    Provides persistent storage for MCP server registrations and tool
    definitions with efficient search capabilities using PostgreSQL's
    built-in full-text search.

    Features:
        - Full-text search with relevance ranking
        - Pagination for large result sets
        - Composite key (server_id, name) for deterministic tool identity
        - MCP-compliant naming validation
        - Automatic search vector maintenance
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        embeddings_client: EmbeddingProvider | None = None,
    ):
        """Initialize PostgreSQL registry over an injected pool.

        Args:
            pool: The xylem-schema pool, built once by
                ``fangorn.xylem.api.resources.XylemResources`` through
                :func:`fangorn.heartwood.db.build_pool` and shared with the metadata
                and lineage stores. The command-timeout audit
                (``docs/investigations/db-command-timeout-audit.md``, "#18")
                found every registry statement under 0.7 s even with
                embeddings on, and registry traffic infrequent, so the registry
                needs neither its own ``max_size`` nor a longer timeout than
                the shared pool's 10 s default; no statement overrides it.
                The caller owns the pool's lifecycle. Schema is created by the
                database migrations.
            embeddings_client: Optional embedding provider (domain port). When
                provided,
                tools are embedded at registration and search blends semantic
                similarity with lexical rank. When None, search is
                lexical-only (the default, backward-compatible behaviour).
        """
        self._pool = pool
        self._embeddings = embeddings_client

    def _ensure_pool(self) -> asyncpg.Pool:
        """The injected connection pool."""
        return self._pool

    async def list_servers(
        self,
        tool_group: str | None = None,
    ) -> list[ServerRegistration]:
        """List all registered servers, optionally filtered by tool_group.

        Args:
            tool_group: Optional filter. If provided, returns global servers
                (tool_group=NULL) plus servers in that group.

        Returns:
            List of server registrations
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            if tool_group is None:
                rows = await conn.fetch(
                    "SELECT * FROM mcp_servers ORDER BY registered_at DESC"
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM mcp_servers
                    WHERE tool_group IS NULL OR tool_group = $1
                    ORDER BY registered_at DESC
                    """,
                    tool_group,
                )
            return [self._row_to_server(row) for row in rows]

    async def get_server(self, server_id: str) -> ServerRegistration | None:
        """Get a specific server registration.

        Args:
            server_id: The server identifier

        Returns:
            Server registration or None if not found
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM mcp_servers WHERE id = $1",
                server_id,
            )
            return self._row_to_server(row) if row else None

    async def put_server(self, registration: ServerRegistration) -> None:
        """Store or update a server registration.

        Args:
            registration: Server registration to store

        Raises:
            ValueError: If server_id contains invalid characters
        """
        if not validate_server_id(registration.id):
            raise ValueError(
                f"Invalid server_id '{registration.id}': must contain only "
                "A-Za-z0-9_- characters and be at most 64 characters long"
            )

        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO mcp_servers (
                    id, name, endpoint, transport, tool_group,
                    heartbeat_enabled, heartbeat_interval_seconds,
                    auth_strategy, auth_config, user_identity_header,
                    metadata, health_status,
                    consecutive_failures, registered_at, last_seen
                ) VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,
                    $14, $15
                )
                ON CONFLICT (id) DO UPDATE SET
                    name = EXCLUDED.name,
                    endpoint = EXCLUDED.endpoint,
                    transport = EXCLUDED.transport,
                    tool_group = EXCLUDED.tool_group,
                    heartbeat_enabled = EXCLUDED.heartbeat_enabled,
                    heartbeat_interval_seconds = EXCLUDED.heartbeat_interval_seconds,
                    auth_strategy = EXCLUDED.auth_strategy,
                    auth_config = EXCLUDED.auth_config,
                    user_identity_header = EXCLUDED.user_identity_header,
                    metadata = EXCLUDED.metadata,
                    health_status = EXCLUDED.health_status,
                    consecutive_failures = EXCLUDED.consecutive_failures,
                    last_seen = EXCLUDED.last_seen
                """,
                registration.id,
                registration.name,
                registration.endpoint,
                registration.transport.value,
                registration.tool_group,
                registration.heartbeat_enabled,
                registration.heartbeat_interval_seconds,
                registration.auth_strategy.value,
                _encode_server_value("auth_config", registration.auth_config),
                registration.user_identity_header,
                registration.metadata,
                registration.health_status.value,
                registration.consecutive_failures,
                registration.registered_at,
                registration.last_seen,
            )

    async def update_server(
        self,
        server_id: str,
        updates: dict[str, object],
    ) -> ServerRegistration | None:
        """Apply a partial update to one server registration.

        Writes only the columns named in ``updates``. That is load-bearing
        rather than cosmetic: reading the row, merging, and re-``put_server``-ing
        it would rewrite the observed-state columns too, so a PATCH landing
        beside a health check would silently revert whatever the heartbeat had
        just written.

        Args:
            server_id: The server to update.
            updates: ``ServerRegistration`` field names mapped to new values.
                Empty is a no-op that still reports the current row, so a
                request that asks for no change is not an error.

        Returns:
            The stored registration after the update, or None if no such server.

        Raises:
            ValueError: If a field is not in :data:`UPDATABLE_SERVER_FIELDS`.
        """
        unknown = set(updates) - UPDATABLE_SERVER_FIELDS
        if unknown:
            raise ValueError(
                "Fields cannot be updated on a server registration: "
                f"{', '.join(sorted(unknown))}"
            )
        if not updates:
            return await self.get_server(server_id)

        assignments: list[str] = []
        params: list = []
        for field, value in updates.items():
            params.append(_encode_server_value(field, value))
            assignments.append(f"{field} = ${len(params)}")
        params.append(server_id)

        # Column names come from UPDATABLE_SERVER_FIELDS above, checked before
        # we get here; every value is bound as a $N placeholder.
        sql = (
            f"UPDATE mcp_servers SET {', '.join(assignments)} "  # nosec B608
            f"WHERE id = ${len(params)} RETURNING *"
        )

        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(sql, *params)
        if row is None:
            return None
        logger.debug(
            f"Updated {len(updates)} field(s) on server {server_id}",
            server_id=server_id,
            fields=sorted(updates),
        )
        return self._row_to_server(row)

    async def delete_server(self, server_id: str) -> bool:
        """Delete a server registration (cascades to tools).

        Args:
            server_id: The server identifier

        Returns:
            True if deleted, False if not found
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM mcp_servers WHERE id = $1",
                server_id,
            )
            deleted = result == "DELETE 1"
            if deleted:
                logger.info(f"Deleted server {server_id} and associated tools")
            return deleted

    async def list_tools(
        self,
        server_id: str | None = None,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> list[ToolDefinition]:
        """List all tools, optionally filtered by server and/or workspace.

        Withheld tools are excluded by default, for the same reason overrides are
        merged by default: a caller who forgets serves what an operator withheld,
        and does it silently. That is not hypothetical — this read feeds the MCP
        passthrough surface, and while it returned withheld tools they stayed in
        every agent's tool menu no matter what an operator did.

        Pass ``include_hidden`` only to reason *about* curation. A facet that
        must render a withheld tool in order to un-hide it should use
        :meth:`list_curated_tools`, which returns the parts unmerged.

        Args:
            server_id: Optional server filter.
            workspace_id: Optional workspace filter. When provided, returns
                globally visible tools (``workspace_id IS NULL``) **plus**
                tools scoped to this workspace. When ``None`` (the
                administrative view), returns all tools regardless of scope.

        Returns:
            List of tool definitions.
        """
        pool = self._ensure_pool()
        conditions: list[str] = []
        params: list = []
        param_idx = 1

        if server_id is not None:
            conditions.append(f"server_id = ${param_idx}")
            params.append(server_id)
            param_idx += 1

        if workspace_id is not None:
            conditions.append(f"(workspace_id IS NULL OR workspace_id = ${param_idx})")
            params.append(workspace_id)
            param_idx += 1

        if not include_hidden:
            conditions.append(_hidden_exclusion())

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        # Only $N parameter placeholders in the WHERE clause.
        sql = (  # nosec B608
            f"SELECT {_TOOL_COLUMNS} FROM mcp_tools {where_clause} "
            "ORDER BY server_id, name"
        )
        async with pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            rows = await conn.fetch(sql, *params)
        return [self._row_to_tool(row) for row in rows]

    async def enumerate_tools(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list[ToolSearchResult]:
        """Enumerate the full authorized tool set — no query, no ranking, no paging.

        This is the discovery-path primitive behind ``data.sources`` (the agent
        introspects a live catalogue: ``dir()``/``help()``), deliberately kept
        separate from ``search_tools``. It returns *every* tool matching the
        structural filters in one query — there is **no LIMIT/OFFSET**, so it
        cannot silently truncate the caller's catalogue the way a
        filter-after-paginate search can. Full-text search / embeddings live
        only on ``search_tools`` (the optional, flag-gated relevance path).

        Args:
            tool_group: Restrict to a server tool-group (e.g. ``data-layers``).
                As with search, ``NULL``-group servers are also matched.
            server_id: Optional single-server filter.
            workspace_id: Workspace scope; globally visible tools always match.

        Returns:
            ToolSearchResult list (relevance fixed at 1.0), ordered by
            server then tool name. Empty when nothing matches.
        """
        pool = self._ensure_pool()
        conditions, params = self._build_search_filters(
            server_id=server_id,
            tool_group=tool_group,
            tool_names=None,
            capabilities=None,
            read_only=None,
            workspace_id=workspace_id,
        )
        where_clause = (  # nosec B608 -- conditions use $N param placeholders
            f"WHERE {' AND '.join(conditions)}" if conditions else ""
        )
        sql = f"""
            SELECT
                t.server_id,
                t.name AS tool_name,
                t.title,
                t.description,
                t.input_schema,
                t.output_schema,
                t.read_only_hint,
                t.destructive_hint,
                t.idempotent_hint,
                t.open_world_hint,
                t.capabilities,
                t.workspace_id,
                t.indexed_at,
                t.override_definition,
                {_JOINED_SERVER_COLUMNS},
                1.0 AS relevance_score
            FROM mcp_tools t
            JOIN mcp_servers s ON t.server_id = s.id
            {where_clause}
            ORDER BY t.server_id, t.name
        """  # nosec B608 -- columns from constant _JOINED_SERVER_COLUMNS; where uses $N
        async with pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            rows = await conn.fetch(sql, *params)
        return [self._row_to_search_result(row) for row in rows]

    async def put_tools(
        self,
        server_id: str,
        tools: list[ToolDefinition],
        *,
        snapshot: int | None = None,
    ) -> bool:
        """Store tools for a server (replaces existing).

        Args:
            server_id: The server identifier
            tools: List of tool definitions to store
            snapshot: Claim from :meth:`claim_tools_snapshot`; the set is
                discarded if a later claim has already committed

        Returns:
            True if the set was stored, False if it was discarded as stale.

        Raises:
            ValueError: If server_id or any tool_name contains invalid characters
        """
        if not validate_server_id(server_id):
            raise ValueError(
                f"Invalid server_id '{server_id}': must contain only "
                "A-Za-z0-9_- characters and be at most 64 characters long"
            )

        for tool in tools:
            if not validate_tool_name(tool.name):
                raise ValueError(
                    f"Invalid tool_name '{tool.name}': must contain only "
                    "A-Za-z0-9_.- characters and be at most 64 characters long"
                )

        pool = self._ensure_pool()
        while True:
            # Curated overrides are desired state and have to outlive the
            # delete/reinsert below. Prepare embeddings outside the transaction
            # so a Bedrock call never holds a database lock.
            prepared_overrides = await self._fetch_overrides(server_id)
            embed_texts = [
                self._embedding_text(
                    tool.with_override(
                        self._parse_override(prepared_overrides.get(tool.name))
                    )
                )
                for tool in tools
            ]
            embeddings: list[list[float] | None] = [None] * len(tools)
            embed_model: str | None = None
            if self._embeddings and tools:
                embed_model = self._embeddings.model_id
                embeddings = await self._embeddings.embed_batch(embed_texts)

            async with pool.acquire() as conn:
                async with conn.transaction():
                    # Refresh and curation serialize on the parent server row.
                    # Locking only rows whose override was already non-null left
                    # first-time overrides unlocked, so one could commit after
                    # the snapshot and then be erased by the replacement.
                    await self._lock_server_for_tool_write(conn, server_id)
                    if snapshot is not None:
                        committed = await conn.fetchval(
                            "SELECT tools_snapshot_committed FROM mcp_servers "
                            "WHERE id = $1",
                            server_id,
                        )
                        # A read that began before the committed one may predate
                        # a change (a deleted tool) the committed set reflects.
                        if committed is not None and snapshot < committed:
                            logger.info(
                                f"Discarded stale tool snapshot for {server_id}",
                                server_id=server_id,
                                snapshot=snapshot,
                                committed=committed,
                            )
                            return False
                    overrides = await self._fetch_overrides(server_id, conn)

                    # An override changed while embeddings were being prepared.
                    # Release the lock and recompute from the new effective text
                    # rather than storing a current override with a stale vector.
                    if overrides != prepared_overrides:
                        continue

                    await conn.execute(
                        "DELETE FROM mcp_tools WHERE server_id = $1",
                        server_id,
                    )

                    if tools:
                        await conn.executemany(
                            """
                            INSERT INTO mcp_tools (
                                server_id, name, title, description, input_schema,
                                output_schema, read_only_hint, destructive_hint,
                                idempotent_hint, open_world_hint, capabilities,
                                indexed_at, workspace_id,
                                embedding, embedding_text, embedding_model,
                                override_definition
                            ) VALUES (
                                $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                                $12, $13, $14, $15, $16, $17
                            )
                            """,
                            [
                                (
                                    server_id,
                                    tool.name,
                                    tool.title,
                                    tool.description,
                                    tool.input_schema,
                                    tool.output_schema or None,
                                    tool.annotations.read_only_hint
                                    if tool.annotations
                                    else False,
                                    tool.annotations.destructive_hint
                                    if tool.annotations
                                    else True,
                                    tool.annotations.idempotent_hint
                                    if tool.annotations
                                    else False,
                                    tool.annotations.open_world_hint
                                    if tool.annotations
                                    else True,
                                    tool.capabilities,
                                    tool.indexed_at,
                                    tool.workspace_id,
                                    embeddings[i],
                                    embed_texts[i]
                                    if embeddings[i] is not None
                                    else None,
                                    embed_model if embeddings[i] is not None else None,
                                    # Every other column here is what the server
                                    # advertised; this one is the operator's and
                                    # is carried through untouched.
                                    overrides.get(tool.name),
                                )
                                for i, tool in enumerate(tools)
                            ],
                        )

                    embedded = sum(1 for e in embeddings if e is not None)
                    logger.debug(
                        f"Stored {len(tools)} tools for server {server_id} "
                        f"({embedded} embedded)",
                        server_id=server_id,
                        tool_count=len(tools),
                        embedded_count=embedded,
                    )
                    if snapshot is not None:
                        await conn.execute(
                            "UPDATE mcp_servers SET tools_snapshot_committed = $2 "
                            "WHERE id = $1",
                            server_id,
                            snapshot,
                        )
                    return True

    async def claim_tools_snapshot(self, server_id: str) -> int | None:
        """Take the next position in a server's re-introspection order."""
        if not validate_server_id(server_id):
            raise ValueError(f"Invalid server_id '{server_id}'")
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT nextval('mcp_tools_snapshot_seq') "
                "FROM mcp_servers WHERE id = $1",
                server_id,
            )

    @staticmethod
    async def _lock_server_for_tool_write(conn, server_id: str) -> None:
        """Serialize replacement and curation for one server's tool set."""
        await conn.fetchval(
            "SELECT id FROM mcp_servers WHERE id = $1 FOR UPDATE",
            server_id,
        )

    async def put_tool_override(
        self,
        server_id: str,
        tool_name: str,
        override: ToolOverride,
    ) -> bool:
        """Store a curated override for one tool.

        Embeds only this tool rather than the server's whole set: an override
        changes what the tool says it does, so the stored vector has to follow,
        but re-embedding N tools to curate one would make curation cost scale
        with the server.

        Args:
            server_id: The server identifier.
            tool_name: The tool to curate.
            override: The curated changes. An override that would change nothing
                (:meth:`ToolOverride.is_empty`) is stored as NULL, so a document
                claiming curation never sits on a tool it does not alter.

        Returns:
            True if the tool exists and was updated, False if no such tool.
        """
        effective_override = None if override.is_empty() else override
        document = (
            None
            if effective_override is None
            else effective_override.model_dump(mode="json", exclude_none=True)
        )
        pool = self._ensure_pool()
        while True:
            introspected = await self.get_tool_curation(server_id, tool_name)
            if introspected is None:
                return False

            # Prepare outside the transaction so a slow Bedrock call never
            # holds the server lock. The locked re-read below detects a refresh
            # that changed the effective text while this was in flight.
            effective = introspected[0].with_override(effective_override)
            embed_text = self._embedding_text(effective)
            embedding: list[float] | None = None
            embed_model: str | None = None
            if self._embeddings:
                embed_model = self._embeddings.model_id
                embedded = await self._embeddings.embed_batch([embed_text])
                embedding = embedded[0] if embedded else None

            async with pool.acquire() as conn:
                async with conn.transaction():
                    await self._lock_server_for_tool_write(conn, server_id)
                    current_row = await conn.fetchrow(
                        f"SELECT {_TOOL_COLUMNS} FROM mcp_tools "  # nosec B608
                        "WHERE server_id = $1 AND name = $2",
                        server_id,
                        tool_name,
                    )
                    if current_row is None:
                        return False

                    if embedding is not None:
                        current_effective = self._row_to_introspected_tool(
                            current_row
                        ).with_override(effective_override)
                        if self._embedding_text(current_effective) != embed_text:
                            continue

                    result = await conn.execute(
                        """
                        UPDATE mcp_tools SET
                            override_definition = $3::jsonb,
                            embedding = COALESCE($4::jsonb, embedding),
                            embedding_text = COALESCE($5, embedding_text),
                            embedding_model = COALESCE($6, embedding_model)
                        WHERE server_id = $1 AND name = $2
                        """,
                        server_id,
                        tool_name,
                        document,
                        embedding,
                        embed_text if embedding is not None else None,
                        embed_model if embedding is not None else None,
                    )
                    return result.endswith("1")

    async def delete_tool_override(self, server_id: str, tool_name: str) -> bool:
        """Drop a tool's override, reverting it to what the server advertises.

        Re-embeds on the introspected text, since that is what the tool means
        again once the override is gone.

        Returns:
            True if the tool exists and was reverted, False if no such tool.
        """
        return await self.put_tool_override(server_id, tool_name, ToolOverride())

    async def count_tools_by_server(
        self,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> dict[str, int]:
        """Count tools per server in one query.

        The inventory needs a count for every server, and a per-server query
        would make the cheapest facet the most expensive one.

        Args:
            workspace_id: Workspace scope. Globally visible tools always count;
                a value also counts tools scoped to that workspace. ``None`` is
                the administrative view and counts every scope.
            include_hidden: Count tools an operator has withheld. False gives
                "tools you can reach", which is what an analyst is asking; True
                gives the server's true total, which is an operator's question.

        Returns:
            Server id to tool count. Servers with no tools are absent, so
            callers should default to 0 rather than expecting a key.
        """
        pool = self._ensure_pool()
        conditions: list[str] = []
        params: list = []
        if workspace_id is not None:
            conditions.append("(workspace_id IS NULL OR workspace_id = $1)")
            params.append(workspace_id)
        if not include_hidden:
            conditions.append(_hidden_exclusion())
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        # Only $N placeholders; no value interpolation.
        sql = (
            f"SELECT server_id, COUNT(*) AS n FROM mcp_tools {where_clause} "  # nosec B608
            "GROUP BY server_id"
        )
        async with pool.acquire() as conn:
            rows = await conn.fetch(sql, *params)
        return {row["server_id"]: row["n"] for row in rows}

    async def list_curated_tools(
        self,
        server_id: str,
        workspace_id: str | None = None,
    ) -> list[tuple[ToolDefinition, ToolOverride | None]]:
        """List a server's tools as (introspected, override) pairs.

        For callers that must reason about curation rather than consume its
        result: a facet has to say what an operator changed, and has to include
        a hidden tool so it can be un-hidden. Everything else should use
        :meth:`list_tools`, which returns effective definitions directly.

        Args:
            server_id: The server whose tools to list.
            workspace_id: Workspace scope. Globally visible tools
                (``workspace_id IS NULL``) are always included; a value also
                includes tools scoped to that workspace. ``None`` is the
                administrative view and includes every scope.

        Returns:
            (introspected definition, override or None) pairs, ordered by tool
            name. The first element is deliberately **not** merged.
        """
        pool = self._ensure_pool()
        sql = f"SELECT {_TOOL_COLUMNS} FROM mcp_tools WHERE server_id = $1"  # nosec B608
        params: list = [server_id]
        if workspace_id is not None:
            sql += " AND (workspace_id IS NULL OR workspace_id = $2)"
            params.append(workspace_id)
        sql += " ORDER BY name"

        async with pool.acquire() as conn:
            rows = await conn.fetch(sql, *params)
        return [self._row_to_curation_pair(row) for row in rows]

    async def get_tool_curation(
        self,
        server_id: str,
        tool_name: str,
    ) -> tuple[ToolDefinition, ToolOverride | None] | None:
        """Get one tool as an (introspected, override) pair.

        Args:
            server_id: The server identifier.
            tool_name: The tool name.

        Returns:
            The unmerged pair, or None if no such tool.
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_TOOL_COLUMNS} FROM mcp_tools "  # nosec B608
                "WHERE server_id = $1 AND name = $2",
                server_id,
                tool_name,
            )
        return self._row_to_curation_pair(row) if row else None

    def _row_to_curation_pair(
        self, row: asyncpg.Record
    ) -> tuple[ToolDefinition, ToolOverride | None]:
        """Split a row into its introspected definition and its override.

        ``_row_to_tool`` merges, which is what almost every caller wants and
        exactly what a curation view must not do. Rather than add a flag there
        that a future reader could set wrongly, this builds the introspected
        definition by handing the merge an absent override.
        """
        return (
            self._row_to_introspected_tool(row),
            self._parse_override(row["override_definition"]),
        )

    async def _fetch_overrides(self, server_id: str, conn=None) -> dict[str, object]:
        """Read a server's stored override documents, keyed by tool name.

        Returns the **raw** jsonb values rather than ``ToolOverride`` instances.
        ``put_tools`` writes these straight back, and round-tripping them through
        the model would silently drop any key the current model does not declare
        — so preservation stays byte-faithful and parsing is a separate,
        failure-tolerant step (:meth:`_parse_override`).

        Args:
            server_id: The server whose overrides to read.
            conn: Read on this connection instead of acquiring one, so the read
                can be enrolled in a caller's transaction.

        Returns:
            Tool name to raw override document. Empty when nothing is curated,
            which is the normal case.
        """
        sql = (
            "SELECT name, override_definition FROM mcp_tools "
            "WHERE server_id = $1 AND override_definition IS NOT NULL"
        )
        if conn is not None:
            rows = await conn.fetch(sql, server_id)
            return {row["name"]: row["override_definition"] for row in rows}
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(sql, server_id)
        return {row["name"]: row["override_definition"] for row in rows}

    @staticmethod
    def _parse_override(raw: object) -> ToolOverride | None:
        """Parse a stored override document, tolerating a bad one.

        Deliberately returns None rather than raising on malformed input.
        Parsing happens on the introspection path, so a single unreadable
        override document must not be able to fail a whole server's refresh —
        the raw value is still preserved by the caller, only the merge is
        skipped.

        Args:
            raw: The decoded jsonb value, or None.

        Returns:
            The parsed override, or None when absent or unreadable.
        """
        if raw is None:
            return None
        try:
            return ToolOverride(**raw)
        except (ValueError, TypeError) as e:
            logger.warning(
                f"Ignoring unreadable tool override document: {e}",
                error=str(e),
            )
            return None

    @staticmethod
    def _embedding_text(tool: ToolDefinition) -> str:
        """Build the text embedded for semantic search.

        Title + name + description — the human-meaningful surface. The
        input_schema is deliberately excluded: it is large, low-signal, and
        already covered (at low weight) by the lexical tsvector.
        """
        parts = [tool.title or "", tool.name or "", tool.description or ""]
        return " ".join(p for p in parts if p).strip()

    async def delete_tools(self, server_id: str) -> bool:
        """Delete all tools for a server.

        Args:
            server_id: The server identifier

        Returns:
            True if any tools were deleted
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM mcp_tools WHERE server_id = $1",
                server_id,
            )
            # Result is like "DELETE 5"
            count = int(result.split()[-1]) if result else 0
            return count > 0

    @staticmethod
    def _build_search_filters(
        server_id: str | None,
        tool_group: str | None,
        tool_names: list[str] | None,
        capabilities: list[str] | None,
        read_only: bool | None,
        workspace_id: str | None,
        include_hidden: bool = False,
    ) -> tuple[list[str], list]:
        """Build parameterized WHERE conditions for tool search.

        Returns ``(conditions, params)`` where each condition references a
        ``$N`` placeholder positionally aligned with ``params``. Pure — no
        I/O — so the filter logic is unit-testable without a database.

        This is the single filter behind ``search_tools``, ``enumerate_tools``
        and the semantic blend, which is why the withheld-tool exclusion lives
        here: adding it once covers every agent-facing discovery path, and a new
        path built on this helper inherits it rather than having to remember.
        """
        conditions: list[str] = []
        params: list = []

        def add(clause_template: str, value) -> None:
            params.append(value)
            conditions.append(clause_template.format(idx=len(params)))

        if server_id is not None:
            add("t.server_id = ${idx}", server_id)
        # A NULL-group server is global, so it matches any requested group.
        if tool_group is not None:
            add("(s.tool_group IS NULL OR s.tool_group = ${idx})", tool_group)
        if tool_names:
            add("t.name = ANY(${idx})", tool_names)
        if capabilities:
            add("t.capabilities && ${idx}", capabilities)
        if read_only is not None:
            add("t.read_only_hint = ${idx}", read_only)
        # Workspace scope filter. NULL-scoped tools are globally visible.
        if workspace_id is not None:
            add("(t.workspace_id IS NULL OR t.workspace_id = ${idx})", workspace_id)

        # Withheld tools never reach an agent — not by lexical search, not by
        # semantic search, not by enumeration. A hidden tool surfacing in
        # results is the leak curation exists to prevent.
        if not include_hidden:
            conditions.append(_hidden_exclusion("t"))

        return conditions, params

    async def search_tools(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        read_only: bool | None = None,
        workspace_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
        include_hidden: bool = False,
    ) -> list[ToolSearchResult]:
        """Search tools with full-text search and pagination.

        Uses PostgreSQL's tsvector for efficient full-text search with
        relevance ranking.

        SECURITY NOTE: This method constructs dynamic SQL queries but all
        user inputs are properly parameterized. No direct string interpolation
        of user-controlled values occurs - all filters use PostgreSQL's $N
        parameter placeholders and the params list.

        Args:
            query: Search query (natural language, supports AND/OR)
            server_id: Optional server filter to narrow results
            tool_group: Optional tool group filter
            tool_names: Optional list of specific tool names to filter by
            capabilities: Optional capability filters
            read_only: Filter by read_only_hint
            workspace_id: Optional workspace scope. When provided, returns
                globally visible tools (``workspace_id IS NULL``) plus
                tools scoped to this workspace. ``None`` = admin view (all).
            limit: Maximum results (default: 20)
            offset: Pagination offset (default: 0)
            include_hidden: Include withheld tools for administrative views.

        Returns:
            List of ToolSearchResult with relevance scores (0-1 range)
        """
        pool = self._ensure_pool()

        conditions, params = self._build_search_filters(
            server_id=server_id,
            tool_group=tool_group,
            tool_names=tool_names,
            capabilities=capabilities,
            read_only=read_only,
            workspace_id=workspace_id,
            include_hidden=include_hidden,
        )
        param_idx = len(params) + 1

        # Full-text search: AND-first with OR-fallback.
        # websearch_to_tsquery uses AND (all terms must match) which gives
        # precise results. If AND returns nothing, we fall back to OR
        # (any term matches) so compound LLM queries like "ASAM maritime
        # piracy" still discover relevant tools.
        #
        # Both strategies tokenize the query through split_camel_case, matching
        # what the index does to the tool name
        # (`setweight(to_tsvector('english', split_camel_case(NEW.name)), 'A')`
        # in the baseline migration). Without it the two sides disagree and an
        # exact tool name can never match: 'ASAMeventsV1' lexes to the single
        # token 'asameventsv1', while the index holds 'asa' 'mevent' 'v' '1'.
        # Verified against the deployed index — the unsplit query returns false
        # for the very tool it names, so an agent asking for a tool it already
        # knows by name got nothing back.
        #
        # Safe for prose: split_camel_case leaves 'find earthquake data'
        # untouched, so ordinary queries tokenize exactly as before.
        if query:
            tsquery_param_idx = param_idx
            params.append(query)
            param_idx += 1

            split_query = f"split_camel_case(${tsquery_param_idx})"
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

        # SECURITY AUDIT: SQL construction below uses f-strings for query structure
        # but ALL user inputs are parameterized via $N placeholders in params list.
        # The tsquery_expr variable contains parameter placeholders, not user data.
        # This pattern has been reviewed and is safe from SQL injection.
        rows = []
        for tsquery_expr, strategy_name in tsquery_strategies:
            if tsquery_expr:
                fts_conditions = conditions + [f"t.search_vector @@ {tsquery_expr}"]
                raw_rank_expr = f"ts_rank_cd(t.search_vector, {tsquery_expr}, 32)"
            else:
                fts_conditions = list(conditions)
                raw_rank_expr = "1.0"

            where_clause = (  # nosec B608 -- conditions use $N param placeholders, tsquery uses websearch_to_tsquery($N)
                f"WHERE {' AND '.join(fts_conditions)}" if fts_conditions else ""
            )

            if tsquery_expr:
                sql = f"""
                    WITH ranked_tools AS (
                        SELECT
                            t.server_id,
                            t.name AS tool_name,
                            t.title,
                            t.description,
                            t.input_schema,
                            t.output_schema,
                            t.read_only_hint,
                            t.destructive_hint,
                            t.idempotent_hint,
                            t.open_world_hint,
                            t.capabilities,
                            t.workspace_id,
                            t.indexed_at,
                            t.override_definition,
                            {_JOINED_SERVER_COLUMNS},
                            {raw_rank_expr} AS raw_score
                        FROM mcp_tools t
                        JOIN mcp_servers s ON t.server_id = s.id
                        {where_clause}
                    ),
                    max_score AS (
                        SELECT GREATEST(MAX(raw_score), 0.0001) AS max_val
                        FROM ranked_tools
                    )
                    SELECT
                        rt.*,
                        CASE
                            WHEN ms.max_val > 0
                                THEN LEAST(rt.raw_score / ms.max_val, 1.0)
                            ELSE 1.0
                        END AS relevance_score
                    FROM ranked_tools rt, max_score ms
                    ORDER BY raw_score DESC, tool_name ASC
                    LIMIT ${limit_idx} OFFSET ${offset_idx}
                """  # nosec B608
            else:
                sql = f"""
                    SELECT
                        t.server_id,
                        t.name AS tool_name,
                        t.title,
                        t.description,
                        t.input_schema,
                        t.output_schema,
                        t.read_only_hint,
                        t.destructive_hint,
                        t.idempotent_hint,
                        t.open_world_hint,
                        t.capabilities,
                        t.workspace_id,
                        t.indexed_at,
                        t.override_definition,
                        {_JOINED_SERVER_COLUMNS},
                        1.0 AS relevance_score
                    FROM mcp_tools t
                    JOIN mcp_servers s ON t.server_id = s.id
                    {where_clause}
                    ORDER BY t.name ASC
                    LIMIT ${limit_idx} OFFSET ${offset_idx}
                """  # nosec B608

            async with pool.acquire() as conn:
                rows = await conn.fetch(sql, *params)

            if rows:
                break  # AND matched — use precise results

        results = [self._row_to_search_result(row) for row in rows]

        # Semantic blend: when embeddings are enabled and there is a query,
        # rerank by combining the lexical score with cosine similarity to the
        # query embedding. This surfaces tools whose meaning matches even when
        # the exact term is absent from the tsvector (e.g. "earthquake" vs a
        # tool described only as "seismic"). Degrades to lexical-only if the
        # query can't be embedded.
        if self._embeddings and query:
            results = await self._blend_semantic(
                query=query,
                lexical_results=results,
                server_id=server_id,
                tool_group=tool_group,
                tool_names=tool_names,
                capabilities=capabilities,
                read_only=read_only,
                workspace_id=workspace_id,
                include_hidden=include_hidden,
                limit=limit,
                offset=offset,
            )

        logger.debug(
            f"Search returned {len(results)} tools",
            query=query,
            tool_group=tool_group,
            limit=limit,
            offset=offset,
        )

        return results

    # Semantic cosine is the base ranking signal; a tool that also matched
    # lexically gets a fixed additive bonus. We deliberately do NOT average the
    # normalized lexical score: within a thin result set, max-normalization
    # inflates a single spurious lexical hit to 1.0, which would then crowd out
    # genuinely relevant semantic matches (observed: a stray "earthquake"
    # substring in SearchTools' schema outranking the USGS seismic tool). A
    # bonus rewards lexical agreement without letting it dominate meaning.
    _LEXICAL_BONUS = 0.15

    async def _blend_semantic(
        self,
        query: str,
        lexical_results: list[ToolSearchResult],
        server_id: str | None,
        tool_group: str | None,
        tool_names: list[str] | None,
        capabilities: list[str] | None,
        read_only: bool | None,
        workspace_id: str | None,
        include_hidden: bool,
        limit: int,
        offset: int,
    ) -> list[ToolSearchResult]:
        """Rerank results by blending lexical rank with query-embedding cosine.

        Scores the full filtered candidate set (tools with embeddings) by
        cosine similarity to the query embedding, unions with the lexical
        results, blends the two scores, and returns the top page. Reuses the
        same filter clauses as the lexical search so scope (workspace, group,
        read-only, …) is identical.
        """
        from fangorn.xylem.infrastructure.clients import cosine_similarity  # noqa: PLC0415

        query_vec = await self._embeddings.embed(query) if self._embeddings else None
        if not query_vec:
            return lexical_results  # embedding failed → lexical-only

        # Fetch the full filtered candidate set with embeddings. Bounded by the
        # small total tool count, so no pagination here — we page after blend.
        conditions, params = self._build_search_filters(
            server_id=server_id,
            tool_group=tool_group,
            tool_names=tool_names,
            capabilities=capabilities,
            read_only=read_only,
            workspace_id=workspace_id,
            include_hidden=include_hidden,
        )
        conditions.append("t.embedding IS NOT NULL")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = f"""
            SELECT
                t.server_id, t.name AS tool_name, t.title, t.description,
                t.input_schema, t.output_schema, t.read_only_hint,
                t.destructive_hint, t.idempotent_hint, t.open_world_hint,
                t.capabilities, t.workspace_id, t.indexed_at, t.embedding,
                t.override_definition,
                {_JOINED_SERVER_COLUMNS},
                0.0 AS relevance_score
            FROM mcp_tools t
            JOIN mcp_servers s ON t.server_id = s.id
            {where_clause}
        """  # nosec B608 -- constant _JOINED_SERVER_COLUMNS; filters use $N placeholders
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            cand_rows = await conn.fetch(sql, *params)

        def _key(r: ToolSearchResult) -> tuple[str, str]:
            return (r.tool.server_id, r.tool.name)

        blended: dict[tuple[str, str], ToolSearchResult] = {}
        lexical_keys = {_key(r) for r in lexical_results}
        for r in lexical_results:
            blended[_key(r)] = r

        # Score = semantic cosine (in [0,1]) + a fixed bonus if the tool also
        # matched lexically. Semantic drives the ranking; lexical only nudges.
        # Clamp to 1.0: the bonus can push a near-1.0 cosine (or an already-1.0
        # lexical score) past the ``le=1.0`` bound on
        # ToolSearchResult.relevance_score, which raises a ValidationError the
        # moment a consumer re-parses the row (e.g. entmoot's sandbox
        # ``catalog.search``), silently breaking tool discovery. The bonus is a
        # ranking nudge, not a magnitude that must survive above the ceiling.
        scored: set[tuple[str, str]] = set()
        for row in cand_rows:
            sem = max(0.0, cosine_similarity(query_vec, row["embedding"] or []))
            key = (row["server_id"], row["tool_name"])
            scored.add(key)
            bonus = self._LEXICAL_BONUS if key in lexical_keys else 0.0
            combined = min(1.0, sem + bonus)
            if key in blended:
                blended[key].relevance_score = combined
            else:
                result = self._row_to_search_result(row)
                result.relevance_score = combined
                blended[key] = result

        # A lexical-only hit with no stored embedding still keeps its lexical
        # score plus the bonus, so it can't silently vanish (clamped, same as
        # above — a 1.0 lexical hit + bonus would otherwise exceed the bound).
        for r in lexical_results:
            if _key(r) not in scored:
                r.relevance_score = min(1.0, r.relevance_score + self._LEXICAL_BONUS)

        ranked = sorted(
            blended.values(),
            key=lambda r: (r.relevance_score, r.tool.name),
            reverse=True,
        )
        return ranked[offset : offset + limit]

    async def get_tool(
        self,
        server_id: str,
        tool_name: str,
    ) -> ToolDefinition | None:
        """Get a tool by its composite key (server_id, name).

        Args:
            server_id: The server identifier
            tool_name: The tool name

        Returns:
            Tool definition or None if not found
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_TOOL_COLUMNS} FROM mcp_tools "  # nosec B608
                "WHERE server_id = $1 AND name = $2",
                server_id,
                tool_name,
            )
            return self._row_to_tool(row) if row else None

    def _row_to_search_result(self, row: asyncpg.Record) -> ToolSearchResult:
        """Convert a joined tool+server search row to a ToolSearchResult.

        The search query aliases the tool's name column (``tool_name``), so the
        tool half is mapped here rather than by ``_row_to_tool``. The server
        half is ``_JOINED_SERVER_COLUMNS``, which keeps the ``mcp_servers``
        column names, so ``_row_to_server`` maps it.

        Curated overrides are applied here too. Search is an agent-facing path,
        so returning the introspected description would mean an agent finding a
        tool by wording it is never shown — the same definition would differ
        depending on whether it arrived via search or via the tool facet.
        """
        annotations = ToolAnnotations(
            read_only_hint=row["read_only_hint"]
            if row["read_only_hint"] is not None
            else False,
            destructive_hint=row["destructive_hint"]
            if row["destructive_hint"] is not None
            else True,
            idempotent_hint=row["idempotent_hint"]
            if row["idempotent_hint"] is not None
            else False,
            open_world_hint=row["open_world_hint"]
            if row["open_world_hint"] is not None
            else True,
        )
        output_schema = (
            (row["output_schema"] or None) if "output_schema" in row.keys() else None
        )
        tool = ToolDefinition(
            name=row["tool_name"],
            server_id=row["server_id"],
            title=row["title"],
            description=row["description"] or "",
            input_schema=row["input_schema"],
            output_schema=output_schema,
            annotations=annotations,
            capabilities=list(row["capabilities"]) if row["capabilities"] else [],
            workspace_id=row["workspace_id"] if "workspace_id" in row.keys() else None,
            indexed_at=row["indexed_at"],
        )
        if "override_definition" in row.keys():
            tool = tool.with_override(self._parse_override(row["override_definition"]))
        return ToolSearchResult(
            tool=tool,
            server=self._row_to_server(row),
            relevance_score=float(row["relevance_score"]),
        )

    def _row_to_server(self, row: asyncpg.Record) -> ServerRegistration:
        """Convert database row to ServerRegistration."""
        return ServerRegistration(
            id=row["id"],
            name=row["name"],
            endpoint=row["endpoint"],
            transport=TransportType(row["transport"]),
            tool_group=row["tool_group"],
            heartbeat_enabled=row["heartbeat_enabled"],
            heartbeat_interval_seconds=row["heartbeat_interval_seconds"],
            auth_config=row["auth_config"] or None,
            metadata=row["metadata"],
            health_status=HealthStatus(row["health_status"]),
            consecutive_failures=row["consecutive_failures"],
            registered_at=row["registered_at"] or datetime.now(timezone.utc),
            last_seen=row["last_seen"],
            **self._outbound_identity(row),
        )

    @staticmethod
    def _outbound_identity(row: asyncpg.Record) -> dict[str, object]:
        """Read a server row's ``auth_strategy`` / ``user_identity_header``.

        Each is read back only when the projection carries it and it is set:
        rows written before the column existed hold NULL, and falling through
        to the model's own default there keeps a single statement of what
        "unset" means.

        Args:
            row: A server row, or a joined tool+server row.

        Returns:
            Keyword arguments for ``ServerRegistration``; empty when unset.
        """
        outbound_identity: dict[str, object] = {}
        if row.get("auth_strategy"):
            outbound_identity["auth_strategy"] = AuthStrategy(row["auth_strategy"])
        if row.get("user_identity_header"):
            outbound_identity["user_identity_header"] = row["user_identity_header"]
        return outbound_identity

    def _row_to_tool(self, row: asyncpg.Record) -> ToolDefinition:
        """Convert a database row to the tool's **effective** definition.

        Any stored override is applied here, so callers get the definition an
        agent should see without having to remember to merge. Merging by default
        rather than behind a flag is deliberate: a read path that forgets would
        serve the uncurated tool — the exact failure this column exists to
        prevent — and would do it silently.

        Callers that must reason about curation itself, rather than consume its
        result, use :meth:`get_tool_curation` or :meth:`list_curated_tools`.

        Note ``hidden`` is not honoured here: withholding is the caller's
        decision, since the audience differs between an agent and an operator.
        """
        introspected = self._row_to_introspected_tool(row)
        # Absent from projections that do not select it (search rows list their
        # columns explicitly), in which case there is nothing to apply.
        if "override_definition" not in row.keys():
            return introspected
        return introspected.with_override(
            self._parse_override(row["override_definition"])
        )

    def _row_to_introspected_tool(self, row: asyncpg.Record) -> ToolDefinition:
        """Convert a row to the definition exactly as the MCP server gave it.

        Observed state only — no override applied. Split out from
        :meth:`_row_to_tool` so a curation view can obtain the unmerged
        definition without a flag on the merging path that a later reader could
        set the wrong way.
        """
        annotations = None
        if "read_only_hint" in row.keys():
            annotations = ToolAnnotations(
                read_only_hint=row["read_only_hint"]
                if row["read_only_hint"] is not None
                else False,
                destructive_hint=row["destructive_hint"]
                if row["destructive_hint"] is not None
                else True,
                idempotent_hint=row["idempotent_hint"]
                if row["idempotent_hint"] is not None
                else False,
                open_world_hint=row["open_world_hint"]
                if row["open_world_hint"] is not None
                else True,
            )

        output_schema = (
            (row["output_schema"] or None) if "output_schema" in row.keys() else None
        )

        return ToolDefinition(
            name=row["name"],
            server_id=row["server_id"],
            title=row.get("title"),
            description=row["description"] or "",
            input_schema=row["input_schema"],
            output_schema=output_schema,
            annotations=annotations,
            capabilities=list(row["capabilities"]) if row["capabilities"] else [],
            workspace_id=row["workspace_id"] if "workspace_id" in row.keys() else None,
            indexed_at=row["indexed_at"] or datetime.now(timezone.utc),
        )

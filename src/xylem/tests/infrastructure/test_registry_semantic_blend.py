"""Unit tests for PostgresServerRegistry semantic-search blending + embedding.

Covers two registration/search pieces previously only exercised end-to-end
against a live cluster:

- ``_blend_semantic`` — the ranking logic that decides *which tool wins* a
  search (``TestBlendSemanticRanking``).
- ``put_tools`` — the registration-time embedding-persistence path: that
  ``embeddings[i]`` stays aligned with ``tools[i]`` and that
  embedding/embedding_text/embedding_model are written for embedded tools and
  NULL for unembedded ones (``TestPutToolsEmbedding``).

Key invariant under test: a genuinely relevant tool found only semantically must
outrank a spurious lexical-only match. Real bug this guards: a query for
"earthquake" returned SearchTools (a stray lexical hit) above USGSSeismicDatav1
until scoring stopped averaging the (max-normalized) lexical score and instead
used semantic cosine as the base with a small additive lexical bonus.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models import (
    ServerRegistration,
    ToolDefinition,
    ToolOverride,
    ToolSearchResult,
    TransportType,
)
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    PostgresServerRegistry,
)


def _server_row(server_id: str, tool_name: str, embedding: list[float] | None):
    """A candidate row shaped like the _blend_semantic SELECT (asyncpg Record-ish)."""
    return {
        "server_id": server_id,
        "tool_name": tool_name,
        "title": tool_name,
        "description": f"{tool_name} description",
        "input_schema": {},
        "output_schema": None,
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": False,
        "open_world_hint": True,
        "capabilities": [],
        "workspace_id": None,
        "indexed_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "embedding": embedding,
        "id": server_id,
        "name": server_id,
        "endpoint": f"http://{server_id}:8000/mcp",
        "transport": TransportType.STREAMABLE_HTTP.value,
        "tool_group": None,
        "heartbeat_enabled": False,
        "heartbeat_interval_seconds": 30,
        "auth_config": None,
        "metadata": {},
        "health_status": "healthy",
        "consecutive_failures": 0,
        "registered_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "last_seen": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "relevance_score": 0.0,
    }


def _lexical_result(server_id: str, tool_name: str, score: float) -> ToolSearchResult:
    tool = ToolDefinition(
        name=tool_name,
        server_id=server_id,
        description=f"{tool_name} description",
        input_schema={},
    )
    server = ServerRegistration(
        id=server_id,
        name=server_id,
        endpoint=f"http://{server_id}:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )
    return ToolSearchResult(tool=tool, server=server, relevance_score=score)


def _registry_with_candidates(query_vec, cand_rows):
    """Build a registry whose embeddings + pool are mocked for _blend_semantic."""
    reg = PostgresServerRegistry(pool=MagicMock())
    reg._embeddings = MagicMock()
    reg._embeddings.embed = AsyncMock(return_value=query_vec)

    conn = AsyncMock()
    conn.fetch = AsyncMock(return_value=cand_rows)
    acquire_cm = AsyncMock()
    acquire_cm.__aenter__.return_value = conn
    pool = MagicMock()
    pool.acquire.return_value = acquire_cm
    reg._pool = pool
    return reg


async def _blend(reg, query, lexical, *, include_hidden=False):
    return await reg._blend_semantic(
        query=query,
        lexical_results=lexical,
        server_id=None,
        tool_group=None,
        tool_names=None,
        capabilities=None,
        read_only=None,
        workspace_id=None,
        include_hidden=include_hidden,
        limit=10,
        offset=0,
    )


class TestBlendSemanticRanking:
    @pytest.mark.asyncio
    async def test_semantic_match_outranks_spurious_lexical(self):
        """The regression: a semantically-strong tool with NO lexical hit must
        beat a semantically-weak tool that got a spurious lexical match."""
        query_vec = [1.0, 0.0]
        # relevant: nearly parallel to query (high cosine); no lexical hit.
        # spurious: near-orthogonal (low cosine); has a lexical hit (bonus).
        rows = [
            _server_row("roots-geospatial-esri-1", "USGSSeismicDatav1", [0.99, 0.14]),
            _server_row("xylem-workspace", "SearchTools", [0.05, 1.0]),
        ]
        reg = _registry_with_candidates(query_vec, rows)
        # Only the spurious tool matched lexically.
        lexical = [_lexical_result("xylem-workspace", "SearchTools", 1.0)]

        results = await _blend(reg, "earthquake", lexical)
        names = [r.tool.name for r in results]
        assert names[0] == "USGSSeismicDatav1", (
            f"Semantic match should rank first; got order {names}"
        )

    @pytest.mark.asyncio
    async def test_lexical_bonus_is_additive_not_dominant(self):
        """Two tools with sub-1.0 cosine: the one that also matched lexically
        gets exactly the fixed bonus on top — a nudge, not a takeover — and the
        bonus breaks the tie. (Cosine kept below 1.0 so the bonus lands under
        the 1.0 ceiling and its additive effect is observable.)"""
        query_vec = [1.0, 0.0]
        # cosine of [0.8, 0.6] with [1.0, 0.0] = 0.8 for both — leaves headroom
        # for the +0.15 bonus without hitting the clamp.
        rows = [
            _server_row("s1", "A", [0.8, 0.6]),  # cosine 0.8, no lexical
            _server_row("s2", "B", [0.8, 0.6]),  # cosine 0.8, + lexical bonus
        ]
        reg = _registry_with_candidates(query_vec, rows)
        lexical = [_lexical_result("s2", "B", 1.0)]

        results = await _blend(reg, "q", lexical)
        by_name = {r.tool.name: r.relevance_score for r in results}
        assert by_name["B"] == pytest.approx(0.8 + reg._LEXICAL_BONUS)
        assert by_name["A"] == pytest.approx(0.8)
        assert results[0].tool.name == "B"  # bonus breaks the tie

    @pytest.mark.asyncio
    async def test_blended_score_never_exceeds_one(self):
        """Regression: a perfect-cosine lexical hit must not blend past 1.0.

        The +lexical-bonus once produced relevance_score=1.15, which violates
        ToolSearchResult's ``le=1.0`` bound and raised a ValidationError the
        moment a consumer (entmoot's sandbox ``catalog.search``) re-parsed the
        row — silently breaking tool discovery. Both blend branches must clamp,
        AND the clamped score must survive re-validation as a ToolSearchResult.
        """
        query_vec = [1.0, 0.0]
        rows = [
            _server_row("s1", "Embedded", [1.0, 0.0]),  # cosine 1.0 + bonus
        ]
        reg = _registry_with_candidates(query_vec, rows)
        # 'Embedded' hits both the embedded-candidate branch AND is lexical;
        # 'LexicalOnly' has no candidate row, so it exercises the lexical-only
        # branch (score 1.0 + bonus).
        lexical = [
            _lexical_result("s1", "Embedded", 1.0),
            _lexical_result("s9", "LexicalOnly", 1.0),
        ]

        results = await _blend(reg, "q", lexical)
        for r in results:
            assert r.relevance_score <= 1.0, (
                f"{r.tool.name} score {r.relevance_score} exceeds the 1.0 bound"
            )
            # The row must round-trip through ToolSearchResult validation —
            # this is exactly what entmoot's catalog.search does and where the
            # bug surfaced.
            ToolSearchResult(
                tool=r.tool, server=r.server, relevance_score=r.relevance_score
            )

    @pytest.mark.asyncio
    async def test_no_query_embedding_falls_back_to_lexical(self):
        """If the query can't be embedded, return the lexical results unchanged
        (degrade to lexical-only, never crash)."""
        reg = _registry_with_candidates(query_vec=None, cand_rows=[])
        lexical = [_lexical_result("s1", "A", 0.9)]
        results = await _blend(reg, "q", lexical)
        assert results == lexical

    @pytest.mark.asyncio
    async def test_semantic_only_candidate_included_even_without_lexical(self):
        """A tool that matched ONLY semantically (absent from lexical results)
        is still surfaced — the whole point of semantic search."""
        query_vec = [1.0, 0.0]
        rows = [
            _server_row("roots-geospatial-esri-1", "USGSSeismicDatav1", [0.95, 0.3])
        ]
        reg = _registry_with_candidates(query_vec, rows)
        results = await _blend(reg, "earthquake", [])  # no lexical hits at all
        assert [r.tool.name for r in results] == ["USGSSeismicDatav1"]
        assert results[0].relevance_score > 0.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_hidden", [False, True])
    async def test_include_hidden_reaches_semantic_candidate_filter(
        self, include_hidden: bool
    ):
        """The hidden flag is forwarded to the semantic candidate SELECT: agents
        (the default) never see withheld tools, and an administrative opt-in
        survives the semantic rerank."""
        reg = _registry_with_candidates([1.0, 0.0], [])

        await _blend(reg, "earthquake", [], include_hidden=include_hidden)

        conn = reg._pool.acquire.return_value.__aenter__.return_value
        sql = conn.fetch.await_args.args[0]
        # ``hidden`` is a STORED generated column on mcp_tools derived from
        # override_definition->>'hidden' (20261026001302); the exclusion reads
        # the column so an index can serve it. That PostgreSQL derives it and
        # that the semantic candidate rows really omit hidden tools is a
        # recorded gap: no integration test covers hidden tools in search.
        assert ("(NOT t.hidden)" in sql) is not include_hidden


def _tool(name: str, description: str = "") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        server_id="s1",
        title=name,
        description=description or f"{name} description",
        input_schema={},
    )


def _tool_row(tool: ToolDefinition) -> dict:
    """Minimal registry row for the introspected-tool mapper."""
    return {
        "server_id": tool.server_id,
        "name": tool.name,
        "title": tool.title,
        "description": tool.description,
        "input_schema": tool.input_schema,
        "output_schema": tool.output_schema,
        "capabilities": tool.capabilities,
        "workspace_id": tool.workspace_id,
        "indexed_at": tool.indexed_at,
    }


def _registry_capturing_inserts(embed_batch_result, model_id="test-model:v1"):
    """Registry with a mocked embeddings client + a pool/conn that captures the
    executemany parameter rows so we can assert what put_tools persisted.

    Returns ``(reg, captured)`` where ``captured`` is a one-element list that
    receives the rows list passed to ``conn.executemany``.
    """
    reg = PostgresServerRegistry(pool=MagicMock())
    reg._embeddings = MagicMock()
    reg._embeddings.model_id = model_id
    reg._embeddings.embed_batch = AsyncMock(return_value=embed_batch_result)

    captured: list = []

    async def _executemany(sql, rows):
        captured.append(rows)

    conn = AsyncMock()
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock(side_effect=_executemany)
    # conn.transaction() is a sync call returning an async context manager.
    txn_cm = AsyncMock()
    txn_cm.__aenter__.return_value = None
    conn.transaction = MagicMock(return_value=txn_cm)

    acquire_cm = AsyncMock()
    acquire_cm.__aenter__.return_value = conn
    pool = MagicMock()
    pool.acquire.return_value = acquire_cm
    reg._pool = pool
    return reg, captured


class TestPutToolsEmbedding:
    """put_tools must persist embeddings aligned to tools, NULL when unembedded.

    Indices below are absolute positions in the INSERT's 17 positional params,
    not offsets from the end. They were negative until ``override_definition``
    was appended, at which point one assertion started reading the wrong column
    and still passed — an uncurated override is NULL, exactly like an unembedded
    vector.
    """

    #: Absolute positions in the INSERT parameter tuple.
    EMBEDDING = 13
    EMBEDDING_TEXT = 14
    EMBEDDING_MODEL = 15
    OVERRIDE = 16

    @pytest.mark.asyncio
    async def test_embeddings_aligned_and_none_guarded(self):
        """A mix of embedded / None embed_batch results must map row-for-row:
        embedded tools carry JSON vector + text + model; None tools carry NULL
        in all three columns. Pins embeddings[i] alignment with tools[i]."""
        tools = [_tool("Embedded", "seismic events"), _tool("Unembedded", "x")]
        # embed_batch returns a vector for the first, None for the second.
        reg, captured = _registry_capturing_inserts([[0.1, 0.2, 0.3], None])

        await reg.put_tools("s1", tools)

        assert len(captured) == 1
        rows = captured[0]
        assert len(rows) == 2
        emb0 = rows[0][self.EMBEDDING]
        text0 = rows[0][self.EMBEDDING_TEXT]
        model0 = rows[0][self.EMBEDDING_MODEL]
        emb1 = rows[1][self.EMBEDDING]
        text1 = rows[1][self.EMBEDDING_TEXT]
        model1 = rows[1][self.EMBEDDING_MODEL]
        # name is param 2 (index 1) — confirm order wasn't scrambled.
        assert rows[0][1] == "Embedded"
        assert rows[1][1] == "Unembedded"
        # Embedded tool: the vector itself (the pool's codec encodes it), its
        # embed text, the model id.
        assert emb0 == [0.1, 0.2, 0.3]
        assert "seismic events" in text0
        assert model0 == "test-model:v1"
        # Unembedded tool: NULL across all three.
        assert emb1 is None and text1 is None and model1 is None
        # Nothing curated, so no override travels with either row.
        assert rows[0][self.OVERRIDE] is None
        assert rows[1][self.OVERRIDE] is None

    @pytest.mark.asyncio
    async def test_no_embeddings_client_writes_all_null(self):
        """With no embeddings client, every row persists NULL embeddings and
        embed_batch is never called (lexical-only, no Bedrock access)."""
        reg, captured = _registry_capturing_inserts([])
        reg._embeddings = None  # lexical-only registry

        await reg.put_tools("s1", [_tool("A"), _tool("B")])

        rows = captured[0]
        for row in rows:
            assert row[self.EMBEDDING] is None
            assert row[self.EMBEDDING_TEXT] is None
            assert row[self.EMBEDDING_MODEL] is None

    @pytest.mark.asyncio
    async def test_override_travels_with_its_tool_and_drives_the_embed_text(self):
        """A curated tool re-embeds on what the agent reads, not the raw text.

        Two properties in one place because they share a cause: put_tools reads
        the stored overrides before embedding, so the same lookup has to both
        survive the reinsert and reach the embedder. Embedding the introspected
        description instead would let semantic search match wording no agent is
        ever shown.
        """
        reg, captured = _registry_capturing_inserts([[0.4], [0.5]])
        conn = reg._pool.acquire.return_value.__aenter__.return_value
        stored = {"description": "Curated wording", "updated_by": "admin"}
        conn.fetch = AsyncMock(
            return_value=[{"name": "Curated", "override_definition": stored}]
        )

        await reg.put_tools(
            "s1", [_tool("Curated", "raw wording"), _tool("Plain", "plain wording")]
        )

        rows = captured[0]
        assert rows[0][1] == "Curated"
        # The override is written back, so the next refresh cannot drop it.
        assert rows[0][self.OVERRIDE] == stored
        assert rows[1][self.OVERRIDE] is None
        # And it is what got embedded.
        assert "Curated wording" in rows[0][self.EMBEDDING_TEXT]
        assert "raw wording" not in rows[0][self.EMBEDDING_TEXT]
        # The uncurated tool still embeds its own introspected text.
        assert "plain wording" in rows[1][self.EMBEDDING_TEXT]


class TestCurationWriteReEmbedding:
    """A curation write must re-embed on what the agent will actually read.

    PDR-002 invariant #3, and the divergence it names is near-undetectable: if
    the stored vector tracks the introspected text while the definition serves
    the curated one, semantic search matches wording no agent is ever shown and
    nothing errors. These tests drive the `if self._embeddings:` branch against
    a fake pool/connection: the route tests use MockServerRegistry and the
    harness above covers only put_tools.
    """

    #: Positions in the UPDATE's parameter tuple (server_id, name, document, ...).
    DOCUMENT = 2
    EMBEDDING = 3
    EMBEDDING_TEXT = 4
    EMBEDDING_MODEL = 5

    @staticmethod
    def _registry_capturing_update(tools, embed_result=(([0.9],),)):
        """Registry whose single-row UPDATE parameters are captured."""
        reg = PostgresServerRegistry(pool=MagicMock())
        reg._embeddings = MagicMock()
        reg._embeddings.model_id = "curation-model:v1"
        reg._embeddings.embed_batch = AsyncMock(side_effect=list(embed_result))

        captured: list = []

        async def _execute(sql, *params):
            captured.append((sql, params))
            return "UPDATE 1"

        conn = AsyncMock()
        conn.execute = AsyncMock(side_effect=_execute)
        conn.fetchrow = AsyncMock(
            side_effect=lambda _sql, _server_id, tool_name: next(
                (_tool_row(tool) for tool in tools if tool.name == tool_name),
                None,
            )
        )
        txn_cm = AsyncMock()
        txn_cm.__aenter__.return_value = None
        conn.transaction = MagicMock(return_value=txn_cm)
        acquire_cm = AsyncMock()
        acquire_cm.__aenter__.return_value = conn
        pool = MagicMock()
        pool.acquire.return_value = acquire_cm
        reg._pool = pool

        async def _curation(server_id, tool_name):
            for tool in tools:
                if tool.name == tool_name:
                    return tool, None
            return None

        reg.get_tool_curation = _curation
        return reg, captured

    @pytest.mark.asyncio
    async def test_put_override_embeds_the_curated_wording(self):
        tools = [_tool("Curated", "raw introspected wording")]
        reg, captured = self._registry_capturing_update(tools)

        assert await reg.put_tool_override(
            "s1", "Curated", ToolOverride(description="curated wording an agent reads")
        )

        _sql, params = captured[0]
        text = params[self.EMBEDDING_TEXT]
        assert "curated wording an agent reads" in text
        # The whole point: the raw wording must NOT be what got embedded.
        assert "raw introspected wording" not in text
        assert params[self.EMBEDDING] == [0.9]
        assert params[self.EMBEDDING_MODEL] == "curation-model:v1"

    @pytest.mark.asyncio
    async def test_refresh_during_embedding_retries_on_current_raw_text(self):
        """A refresh cannot leave a new override paired with an old vector."""
        old = _tool("Curated", "old introspected wording")
        new = _tool("Curated", "new introspected wording")
        reg, captured = self._registry_capturing_update(
            [old],
            embed_result=([[0.1]], [[0.2]]),
        )
        reg.get_tool_curation = AsyncMock(side_effect=[(old, None), (new, None)])
        conn = reg._pool.acquire.return_value.__aenter__.return_value
        conn.fetchrow = AsyncMock(side_effect=[_tool_row(new), _tool_row(new)])

        assert await reg.put_tool_override(
            "s1",
            "Curated",
            ToolOverride(title="Curated title"),
        )

        assert reg._embeddings.embed_batch.await_count == 2
        first_text = reg._embeddings.embed_batch.await_args_list[0].args[0][0]
        second_text = reg._embeddings.embed_batch.await_args_list[1].args[0][0]
        assert "old introspected wording" in first_text
        assert "new introspected wording" in second_text
        assert len(captured) == 1
        assert captured[0][1][self.EMBEDDING_TEXT] == second_text
        assert captured[0][1][self.EMBEDDING] == [0.2]

    @pytest.mark.asyncio
    async def test_only_the_curated_tool_is_re_embedded(self):
        """Curating one tool must not cost an embed of the server's whole set."""
        tools = [_tool("Curated", "raw one"), _tool("Untouched", "raw two")]
        reg, captured = self._registry_capturing_update(tools)

        await reg.put_tool_override(
            "s1", "Curated", ToolOverride(description="new wording")
        )

        reg._embeddings.embed_batch.assert_awaited_once()
        batch = reg._embeddings.embed_batch.await_args.args[0]
        assert len(batch) == 1
        assert "new wording" in batch[0]
        # One row touched, named by server_id + tool name.
        assert len(captured) == 1
        assert captured[0][1][0] == "s1"
        assert captured[0][1][1] == "Curated"

    @pytest.mark.asyncio
    async def test_revert_re_embeds_on_the_introspected_text(self):
        """Reverting must put the vector back on what the server advertises.

        delegate_tool_override clears the document; if the vector kept tracking
        the removed curated wording, semantic search would go on matching text
        that no longer exists anywhere.
        """
        tools = [_tool("Curated", "raw introspected wording")]
        reg, captured = self._registry_capturing_update(tools)

        assert await reg.delete_tool_override("s1", "Curated")

        _sql, params = captured[0]
        assert params[self.DOCUMENT] is None
        assert "raw introspected wording" in params[self.EMBEDDING_TEXT]

"""Tests for citation resolution: block ids → page and bbox from chunk rows.

The pool is a real in-memory DuckDB over a local parquet file, so the block-id
filter runs as the SQL Xylem actually sends; only storage-scope validation is
stubbed.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import duckdb
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models import TEXT_EXTRACTION_TRANSFORMATION, CitationResolution
from fangorn.xylem.api.mcp.server import create_mcp_app, create_workspace_mcp_app
from fangorn.xylem.application.use_cases.citations import resolve_citations
from fangorn.xylem.domain.exceptions import (
    CitationResolutionError,
    ObjectLocationDeniedException,
)
from fangorn.xylem.domain.models import CitationLimits, WorkspaceObjectMeta
from fangorn.xylem.domain.services import ObjectCatalogueService

CHUNK_SQL = """
SELECT block_id, block_type, document_id, page, text,
       bbox_left::DOUBLE AS bbox_left, bbox_top::DOUBLE AS bbox_top,
       bbox_width::DOUBLE AS bbox_width, bbox_height::DOUBLE AS bbox_height
FROM (VALUES
  ('b1', 'LAYOUT_TEXT', 'doc-1', 4, 'Berth 7 shows corrosion', 0.1, 0.2, 0.5, 0.1),
  ('b2', 'TABLE', 'doc-1', 5, 'a | b', 0.0, 0.0, 1.0, 0.5),
  ('b6', 'LAYOUT_TEXT', 'doc-gone', 3, 'edge', 0.9, 0.9, 0.3, 0.3),
  ('b8', 'LAYOUT_TEXT', 'doc-1', 1, repeat('x', 5000), 0.1, 0.1, 0.2, 0.2)
) AS t(block_id, block_type, document_id, page, text,
       bbox_left, bbox_top, bbox_width, bbox_height)
"""


async def resolve(
    datastore,
    request_context,
    dataset_id,
    block_ids,
    *,
    max_citations: int = 50,
    max_text_chars: int = 2000,
    max_lineage_depth: int = 4,
    max_lineage_nodes: int = 25,
):
    return await resolve_citations(
        datastore,
        request_context,
        dataset_id,
        block_ids,
        limits=CitationLimits(
            max_citations_per_call=max_citations,
            max_citation_text_chars=max_text_chars,
            max_lineage_depth=max_lineage_depth,
            max_lineage_nodes=max_lineage_nodes,
        ),
    )


class _DuckPool:
    """Async facade over a real DuckDB connection, shaped like the xylem pool."""

    def __init__(self) -> None:
        self.conn = duckdb.connect()

    async def query(self, sql, params=None, result_type=None, *, workspace_id=None):
        result = self.conn.execute(sql, params) if params else self.conn.execute(sql)
        if result_type is None:
            return result.df()
        return result.fetchall()


@pytest.fixture
def chunk_file(tmp_path: Path) -> Path:
    path = tmp_path / "chunks.parquet"
    duckdb.connect().execute(f"COPY ({CHUNK_SQL}) TO '{path}' (FORMAT parquet)")
    return path


def _meta(
    dataset_id: str,
    *,
    title: str | None = None,
    structure: DataStructure = DataStructure.STRUCTURED,
    status: DatasetStatus = DatasetStatus.COMPLETE,
    transformation: str | None = None,
    parents: list[str] | None = None,
    workspace_id: str = "ws-1",
) -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id=workspace_id,
        structure=structure,
        source="test",
        title=title or dataset_id,
        location=f"s3://bucket/{workspace_id}/{dataset_id}.parquet",
        status=status,
        transformation=transformation,
        parent_dataset_ids=parents or [],
    )


def _extraction(dataset_id: str = "chunks", **kwargs) -> WorkspaceObjectMeta:
    return _meta(dataset_id, transformation=TEXT_EXTRACTION_TRANSFORMATION, **kwargs)


class _FakeMetadataStore:
    """The catalogue's metadata port, keyed by (workspace, id) like Postgres."""

    def __init__(self, datasets: dict[str, WorkspaceObjectMeta]) -> None:
        self.datasets = datasets

    async def get_dataset(self, workspace_id, dataset_id):
        meta = self.datasets.get(dataset_id)
        return meta if meta and meta.workspace_id == workspace_id else None


@pytest.fixture
def datastore(chunk_file: Path):
    """A real ObjectCatalogueService over a fake metadata port and real DuckDB.

    The catalogue's own access lookup (the caller's workspace only)
    and its scope-checked row read both run. ``store.catalogue`` holds the metas
    and ``store.files`` the parquet each is read from; tests add other datasets
    (subsets, look-alikes) to the same two dicts. ``chunks`` is a real
    extraction over the source document ``doc-1``.
    """
    catalogue = {
        "chunks": _extraction(parents=["doc-1"]),
        "doc-1": _meta(
            "doc-1", title="Q3 Inspection Report.pdf", structure=DataStructure.BLOB
        ),
    }
    store = ObjectCatalogueService(
        handler=MagicMock(bucket="bucket", prefix="xylem"),
        metadata_store=_FakeMetadataStore(catalogue),
        query_service=MagicMock(pool=_DuckPool()),
    )
    store.catalogue = catalogue
    store.files = {"chunks": chunk_file}

    def read_expr(meta, *, expected_bucket, data_prefix):
        return f"read_parquet('{store.files[meta.id]}')"

    with patch(
        "fangorn.xylem.domain.services.catalogue.workspace_read_expr",
        side_effect=read_expr,
    ):
        yield store


@pytest.fixture
def request_context() -> MagicMock:
    ctx = MagicMock()
    ctx.workspace_id = "ws-1"
    return ctx


class TestResolve:
    async def test_reads_page_bbox_and_title_from_the_row(
        self, datastore, request_context
    ):
        result = await resolve(datastore, request_context, "chunks", ["b1"])

        assert result.rejected == []
        [citation] = result.citations
        assert citation.dataset_id == "chunks"
        assert citation.block_id == "b1"
        assert citation.document_id == "doc-1"
        assert citation.document_title == "Q3 Inspection Report.pdf"
        assert citation.block_type == "LAYOUT_TEXT"
        assert citation.page == 4
        assert citation.bbox.model_dump() == pytest.approx({
            "left": 0.1,
            "top": 0.2,
            "width": 0.5,
            "height": 0.1,
        })
        assert citation.text == "Berth 7 shows corrosion"

    async def test_an_extraction_in_another_workspace_is_not_found(
        self, datastore, request_context
    ):
        # The catalogue's own lookup decides, and it reads only the caller's
        # workspace.
        datastore.catalogue["chunks"] = _extraction(
            parents=["doc-1"], workspace_id="ws-other"
        )

        with pytest.raises(CitationResolutionError, match="not found"):
            await resolve(datastore, request_context, "chunks", ["b1"])

    async def test_results_follow_request_order_and_dedupe(
        self, datastore, request_context
    ):
        result = await resolve(datastore, request_context, "chunks", ["b2", "b1", "b2"])

        assert [c.block_id for c in result.citations] == ["b2", "b1"]

    async def test_unknown_block_id_is_rejected_not_invented(
        self, datastore, request_context
    ):
        result = await resolve(datastore, request_context, "chunks", ["b1", "made-up"])

        assert [c.block_id for c in result.citations] == ["b1"]
        [rejected] = result.rejected
        assert rejected.block_id == "made-up"
        assert "no block with this id" in rejected.reason

    async def test_missing_source_document_keeps_the_citation_untitled(
        self, datastore, request_context
    ):
        result = await resolve(datastore, request_context, "chunks", ["b6"])

        assert result.citations[0].document_id == "doc-gone"
        assert result.citations[0].document_title is None

    async def test_text_cap_comes_from_the_caller(self, datastore, request_context):
        result = await resolve(
            datastore, request_context, "chunks", ["b8"], max_text_chars=100
        )

        assert len(result.citations[0].text) == 100


class TestRefusals:
    async def test_dataset_outside_the_callers_workspaces(
        self, datastore, request_context
    ):
        with pytest.raises(CitationResolutionError, match="not found"):
            await resolve(datastore, request_context, "other-ws", ["b1"])

    async def test_empty_block_ids(self, datastore, request_context):
        with pytest.raises(CitationResolutionError, match="empty"):
            await resolve(datastore, request_context, "chunks", [])

    async def test_too_many_block_ids(self, datastore, request_context):
        with pytest.raises(CitationResolutionError, match="at most 2"):
            await resolve(
                datastore,
                request_context,
                "chunks",
                ["b1", "b2", "b6"],
                max_citations=2,
            )

    async def test_blob_dataset(self, datastore, request_context):
        with pytest.raises(CitationResolutionError, match="not a document extraction"):
            await resolve(datastore, request_context, "doc-1", ["b1"])

    async def test_dataset_still_processing(self, datastore, request_context):
        datastore.catalogue["chunks"] = _extraction(status=DatasetStatus.PENDING)

        with pytest.raises(CitationResolutionError, match="no readable data"):
            await resolve(datastore, request_context, "chunks", ["b1"])

    async def test_location_outside_the_workspace_is_refused(
        self, datastore, request_context
    ):
        with patch(
            "fangorn.xylem.domain.services.catalogue.workspace_read_expr",
            side_effect=ObjectLocationDeniedException("outside workspace"),
        ):
            with pytest.raises(CitationResolutionError, match="cannot be read"):
                await resolve(datastore, request_context, "chunks", ["b1"])

    async def test_non_chunk_dataset(self, datastore, request_context, tmp_path):
        other = tmp_path / "other.parquet"
        duckdb.connect().execute(
            f"COPY (SELECT 1 AS block_id, 'x' AS name) TO '{other}' (FORMAT parquet)"
        )
        datastore.files["chunks"] = other

        with pytest.raises(CitationResolutionError, match="missing columns"):
            await resolve(datastore, request_context, "chunks", ["b1"])


class TestProvenance:
    """Geometry comes only from a document extraction, never from a dataset the
    agent or a user wrote — even one that carries all the right columns."""

    @staticmethod
    def _write(path: Path, bbox_left: float, block_id: str = "b1") -> Path:
        duckdb.connect().execute(
            f"COPY (SELECT '{block_id}' AS block_id, 'LAYOUT_TEXT' AS block_type, "
            "'doc-1' AS document_id, 9 AS page, 'forged' AS text, "
            f"{bbox_left}::DOUBLE AS bbox_left, 0.5::DOUBLE AS bbox_top, "
            "0.3::DOUBLE AS bbox_width, 0.3::DOUBLE AS bbox_height) "
            f"TO '{path}' (FORMAT parquet)"
        )
        return path

    async def test_lookalike_with_the_right_columns_is_refused(
        self, datastore, request_context, tmp_path
    ):
        # What `SELECT ..., 0.4 AS bbox_left` saved by the agent, or an uploaded
        # parquet, looks like: the columns, but no extraction behind it.
        datastore.catalogue["fake"] = _meta("fake")
        datastore.files["fake"] = self._write(tmp_path / "fake.parquet", 0.4)

        with pytest.raises(CitationResolutionError, match="not a document extraction"):
            await resolve(datastore, request_context, "fake", ["b1"])

    async def test_lookalike_derived_from_a_non_extraction_is_refused(
        self, datastore, request_context, tmp_path
    ):
        datastore.catalogue["fake"] = _meta("fake", parents=["doc-1"])
        datastore.files["fake"] = self._write(tmp_path / "fake.parquet", 0.4)

        with pytest.raises(CitationResolutionError, match="not a document extraction"):
            await resolve(datastore, request_context, "fake", ["b1"])

    async def test_derived_subset_takes_geometry_from_the_extraction(
        self, datastore, request_context, tmp_path
    ):
        # The subset descends from the extraction but rewrote bbox_left.
        datastore.catalogue["subset"] = _meta(
            "subset", transformation="sql_query", parents=["chunks"]
        )
        datastore.files["subset"] = self._write(tmp_path / "subset.parquet", 0.9)

        result = await resolve(datastore, request_context, "subset", ["b1"])

        [citation] = result.citations
        assert citation.dataset_id == "chunks"
        assert citation.page == 4
        assert citation.bbox.left == pytest.approx(0.1)
        assert citation.text == "Berth 7 shows corrosion"

    async def test_a_block_only_the_subset_claims_is_not_citable(
        self, datastore, request_context, tmp_path
    ):
        datastore.catalogue["subset"] = _meta("subset", parents=["chunks"])
        datastore.files["subset"] = self._write(
            tmp_path / "subset.parquet", 0.4, block_id="invented"
        )

        result = await resolve(datastore, request_context, "subset", ["invented"])

        assert result.citations == []
        assert result.rejected[0].block_id == "invented"

    async def test_lineage_is_followed_through_several_hops(
        self, datastore, request_context
    ):
        datastore.catalogue["s1"] = _meta("s1", parents=["chunks"])
        datastore.catalogue["s2"] = _meta("s2", parents=["s1"])

        result = await resolve(datastore, request_context, "s2", ["b1"])

        assert [c.dataset_id for c in result.citations] == ["chunks"]

    @staticmethod
    def _chain(datastore, hops: int) -> str:
        parent = "chunks"
        for i in range(hops):
            datastore.catalogue[f"c{hops}-{i}"] = _meta(
                f"c{hops}-{i}", parents=[parent]
            )
            parent = f"c{hops}-{i}"
        return parent

    async def test_a_dataset_at_the_depth_cap_still_traces(
        self, datastore, request_context
    ):
        reachable = self._chain(datastore, 4)

        result = await resolve(
            datastore, request_context, reachable, ["b1"], max_lineage_depth=4
        )

        assert [c.dataset_id for c in result.citations] == ["chunks"]

    async def test_a_dataset_past_the_depth_cap_says_it_ran_out_of_steps(
        self, datastore, request_context
    ):
        too_deep = self._chain(datastore, 5)

        with pytest.raises(CitationResolutionError) as raised:
            await resolve(
                datastore, request_context, too_deep, ["b1"], max_lineage_depth=4
            )

        message = str(raised.value)
        assert "within 4 derivation steps" in message
        assert "not a document extraction" not in message
        assert "cite from the extraction itself" in message

    async def test_raising_the_depth_cap_makes_the_deep_dataset_citable(
        self, datastore, request_context
    ):
        too_deep = self._chain(datastore, 5)

        result = await resolve(
            datastore, request_context, too_deep, ["b1"], max_lineage_depth=6
        )

        assert [c.dataset_id for c in result.citations] == ["chunks"]

    async def test_a_dataset_wider_than_the_node_cap_says_it_ran_out_of_room(
        self, datastore, request_context
    ):
        for i in range(6):
            datastore.catalogue[f"p{i}"] = _meta(f"p{i}")
        datastore.catalogue["wide"] = _meta("wide", parents=[f"p{i}" for i in range(6)])

        with pytest.raises(CitationResolutionError, match="3 datasets"):
            await resolve(
                datastore, request_context, "wide", ["b1"], max_lineage_nodes=3
            )

    async def test_truncation_does_not_hide_an_extraction_that_was_found(
        self, datastore, request_context
    ):
        # Wide enough to hit the node cap, but the extraction is among the
        # parents that were looked at, so the citation resolves.
        datastore.catalogue["junk"] = _meta("junk")
        datastore.catalogue["wide"] = _meta("wide", parents=["chunks", "junk", "x"])

        result = await resolve(
            datastore, request_context, "wide", ["b1"], max_lineage_nodes=3
        )

        assert [c.dataset_id for c in result.citations] == ["chunks"]

    async def test_a_lineage_cycle_terminates(self, datastore, request_context):
        datastore.catalogue["a"] = _meta("a", parents=["b"])
        datastore.catalogue["b"] = _meta("b", parents=["a"])

        with pytest.raises(CitationResolutionError, match="not a document extraction"):
            await resolve(datastore, request_context, "a", ["b1"])

    async def test_an_unreadable_parent_does_not_vouch_for_the_dataset(
        self, datastore, request_context
    ):
        # The extraction exists, but not in a workspace this caller can read.
        datastore.catalogue["hidden-chunks"] = _extraction(
            "hidden-chunks", workspace_id="ws-private"
        )
        datastore.catalogue["subset"] = _meta("subset", parents=["hidden-chunks"])

        with pytest.raises(CitationResolutionError) as raised:
            await resolve(datastore, request_context, "subset", ["b1"])

        message = str(raised.value)
        assert "could not be read here" in message
        assert "not a document extraction" not in message

    async def test_a_genuine_non_extraction_still_says_so(
        self, datastore, request_context
    ):
        datastore.catalogue["plain"] = _meta("plain", parents=["doc-1"])

        with pytest.raises(CitationResolutionError, match="not a document extraction"):
            await resolve(datastore, request_context, "plain", ["b1"])

    async def test_a_subset_of_several_extractions_reads_each(
        self, datastore, request_context, tmp_path
    ):
        datastore.catalogue["chunks-2"] = _extraction("chunks-2", parents=["doc-1"])
        datastore.files["chunks-2"] = self._write(
            tmp_path / "chunks-2.parquet", 0.7, block_id="z9"
        )
        datastore.catalogue["union"] = _meta("union", parents=["chunks", "chunks-2"])

        result = await resolve(datastore, request_context, "union", ["b1", "z9"])

        assert {c.block_id: c.dataset_id for c in result.citations} == {
            "b1": "chunks",
            "z9": "chunks-2",
        }


class TestMcpTool:
    @pytest.fixture
    def mcp_app(self, datastore):
        return create_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=MagicMock(),
            metadata_store=MagicMock(),
            gateway_service=MagicMock(),
            warden_client=AsyncMock(),
            server_name="test-xylem",
        )

    async def _call(self, mcp_app, request_context, dataset_id, block_ids):
        tool = mcp_app._tool_manager._tools["ResolveCitations"]
        ctx = MagicMock()
        ctx.request_context = MagicMock()
        ctx.request_context.meta = {}
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=request_context,
        ):
            return await tool.fn(ctx, dataset_id, block_ids)

    async def test_returns_one_json_resolution_block(self, mcp_app, request_context):
        [content] = await self._call(mcp_app, request_context, "chunks", ["b1", "zz"])

        resolution = CitationResolution.model_validate(json.loads(content.text))
        assert [c.block_id for c in resolution.citations] == ["b1"]
        assert [r.block_id for r in resolution.rejected] == ["zz"]

    async def test_request_level_failure_is_a_tool_error(
        self, mcp_app, datastore, request_context
    ):
        with pytest.raises(McpError, match="not found") as raised:
            await self._call(mcp_app, request_context, "nope", ["b1"])

        assert raised.value.error.data == {"error_code": "DATASET_NOT_FOUND"}
        assert json.loads(raised.value.error.message)["error_code"] == (
            "DATASET_NOT_FOUND"
        )

    async def test_call_limit_comes_from_the_app_not_the_module(
        self, datastore, request_context
    ):
        app = create_mcp_app(
            datastore=datastore,
            query_service=MagicMock(),
            metadata_store=MagicMock(),
            gateway_service=MagicMock(),
            warden_client=AsyncMock(),
            citation_limits=CitationLimits(max_citations_per_call=1),
        )

        with pytest.raises(McpError, match="at most 1") as raised:
            await self._call(app, request_context, "chunks", ["b1", "b2"])

        assert raised.value.error.data == {"error_code": "VALIDATION_ERROR"}

    async def test_text_cap_comes_from_the_app_not_the_module(
        self, datastore, request_context
    ):
        app = create_mcp_app(
            datastore=datastore,
            query_service=MagicMock(),
            metadata_store=MagicMock(),
            gateway_service=MagicMock(),
            warden_client=AsyncMock(),
            citation_limits=CitationLimits(max_citation_text_chars=10),
        )

        [content] = await self._call(app, request_context, "chunks", ["b8"])

        resolution = CitationResolution.model_validate(json.loads(content.text))
        assert len(resolution.citations[0].text) == 10

    async def test_a_client_sees_an_error_result_carrying_the_code(
        self, mcp_app, request_context
    ):
        """Through a real MCP session, not tool.fn: the result is an error and
        the structured code travels in it for the gateway to classify."""
        from mcp.shared.memory import create_connected_server_and_client_session

        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=request_context,
        ):
            async with create_connected_server_and_client_session(
                mcp_app._mcp_server
            ) as client:
                result = await client.call_tool(
                    "ResolveCitations", {"dataset_id": "nope", "block_ids": ["b1"]}
                )

        assert result.isError
        assert '"error_code": "DATASET_NOT_FOUND"' in result.content[0].text

    @pytest.mark.parametrize("factory", [create_mcp_app, create_workspace_mcp_app])
    def test_the_apps_cannot_be_built_without_citation_limits(self, factory, datastore):
        """A missing config fails loudly instead of running on defaults."""
        with pytest.raises(TypeError, match="citation_limits"):
            factory(
                datastore=datastore,
                query_service=MagicMock(),
                metadata_store=MagicMock(),
                gateway_service=MagicMock(),
                warden_client=AsyncMock(),
            )

    async def test_requires_workspace_context(self, mcp_app):
        tool = mcp_app._tool_manager._tools["ResolveCitations"]
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            side_effect=RuntimeError("no context"),
        ):
            with pytest.raises(McpError, match="Authentication required") as raised:
                await tool.fn(MagicMock(), "chunks", ["b1"])

        assert raised.value.error.data == {"error_code": "AUTH_REQUIRED"}


class TestErrorCodes:
    """Every request-level refusal carries a structured code, so Entmoot and the
    UI can tell invalid input, not-found, unavailable data and access denial
    apart without parsing the message."""

    @staticmethod
    async def _code(datastore, request_context, dataset_id="chunks", ids=("b1",), **kw):
        with pytest.raises(CitationResolutionError) as raised:
            await resolve(datastore, request_context, dataset_id, list(ids), **kw)
        return raised.value.error_code

    async def test_empty_block_ids_are_invalid_input(self, datastore, request_context):
        assert (
            await self._code(datastore, request_context, ids=())
            == ErrorCode.VALIDATION_ERROR
        )

    async def test_too_many_block_ids_are_invalid_input(
        self, datastore, request_context
    ):
        code = await self._code(
            datastore, request_context, ids=("b1", "b2", "b6"), max_citations=2
        )

        assert code == ErrorCode.VALIDATION_ERROR

    async def test_an_unknown_dataset_is_not_found(self, datastore, request_context):
        assert (
            await self._code(datastore, request_context, "nope")
            == ErrorCode.DATASET_NOT_FOUND
        )

    async def test_a_non_extraction_is_invalid_input(self, datastore, request_context):
        assert (
            await self._code(datastore, request_context, "doc-1")
            == ErrorCode.VALIDATION_ERROR
        )

    async def test_a_trace_past_the_depth_cap_is_invalid_input(
        self, datastore, request_context
    ):
        parent = "chunks"
        for i in range(3):
            datastore.catalogue[f"d{i}"] = _meta(f"d{i}", parents=[parent])
            parent = f"d{i}"

        code = await self._code(datastore, request_context, parent, max_lineage_depth=1)

        assert code == ErrorCode.VALIDATION_ERROR

    async def test_an_unreadable_parent_is_unavailable_data(
        self, datastore, request_context
    ):
        datastore.catalogue["subset"] = _meta("subset", parents=["gone"])

        assert (
            await self._code(datastore, request_context, "subset")
            == ErrorCode.DATA_UNAVAILABLE
        )

    async def test_a_dataset_still_processing_is_unavailable_data(
        self, datastore, request_context
    ):
        datastore.catalogue["chunks"] = _extraction(status=DatasetStatus.PENDING)

        assert (
            await self._code(datastore, request_context) == ErrorCode.DATA_UNAVAILABLE
        )

    async def test_a_location_refusal_keeps_the_causes_code(
        self, datastore, request_context
    ):
        with patch(
            "fangorn.xylem.domain.services.catalogue.workspace_read_expr",
            side_effect=ObjectLocationDeniedException("outside workspace"),
        ):
            code = await self._code(datastore, request_context)

        assert code == ErrorCode.WORKSPACE_ACCESS_DENIED

    async def test_missing_columns_keep_the_causes_code(
        self, datastore, request_context, tmp_path
    ):
        other = tmp_path / "other.parquet"
        duckdb.connect().execute(
            f"COPY (SELECT 1 AS block_id, 'x' AS name) TO '{other}' (FORMAT parquet)"
        )
        datastore.files["chunks"] = other

        assert await self._code(datastore, request_context) == ErrorCode.SCHEMA_MISMATCH


class TestLookupFailures:
    """Only a clean ``None`` means a dataset is missing. A lookup that fails is a
    real error and must not be reported as "deleted or unreadable"."""

    @staticmethod
    def _failing_for(datastore, dataset_id: str):
        original = datastore.get_meta

        async def flaky(workspace_id, requested):
            if requested == dataset_id:
                raise RuntimeError("metadata store down")
            return await original(workspace_id, requested)

        return patch.object(datastore, "get_meta", flaky)

    async def test_a_failing_parent_lookup_is_an_error_not_an_unreadable_parent(
        self, datastore, request_context
    ):
        datastore.catalogue["subset"] = _meta("subset", parents=["chunks"])

        with self._failing_for(datastore, "chunks"):
            with pytest.raises(CitationResolutionError) as raised:
                await resolve(datastore, request_context, "subset", ["b1"])

        assert "metadata store down" in str(raised.value)
        assert "could not be read here" not in str(raised.value)
        assert raised.value.error_code == ErrorCode.INVOCATION_ERROR

    async def test_a_failing_title_lookup_is_an_error_not_an_untitled_citation(
        self, datastore, request_context
    ):
        with self._failing_for(datastore, "doc-1"):
            with pytest.raises(CitationResolutionError) as raised:
                await resolve(datastore, request_context, "chunks", ["b1"])

        assert "metadata store down" in str(raised.value)
        assert "doc-1" in str(raised.value)
        assert raised.value.error_code == ErrorCode.INVOCATION_ERROR

    async def test_a_clean_none_is_still_an_untitled_citation(
        self, datastore, request_context
    ):
        del datastore.catalogue["doc-1"]

        result = await resolve(datastore, request_context, "chunks", ["b1"])

        assert result.citations[0].document_title is None


class TestRefusalWording:
    async def test_the_agent_is_pointed_at_a_text_extraction_dataset(
        self, datastore, request_context
    ):
        with pytest.raises(CitationResolutionError) as raised:
            await resolve(datastore, request_context, "doc-1", ["b1"])

        message = str(raised.value)
        assert "text-extraction dataset" in message
        # Not only AnalyzeDocument: GetDocumentAnalysis writes these too.
        assert "AnalyzeDocument" not in message

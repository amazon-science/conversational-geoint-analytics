"""Tests for LineageService graph assembly logic."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.models.lineage import InvocationRow, LineageEdgeRow
from fangorn.xylem.domain.services.lineage import LineageService


def _edge(workspace_id, invocation_id, dataset_id, direction):
    """Build a lineage edge row (keyword-only, as the model requires)."""
    return LineageEdgeRow(
        workspace_id=workspace_id,
        invocation_id=invocation_id,
        dataset_id=dataset_id,
        direction=direction,
    )


def _invocation(invocation_id, server_id, *, tool_name="Tool", status="complete"):
    """Build a tool-invocation row (only id + server_id matter to these tests)."""
    return InvocationRow(
        id=invocation_id,
        workspace_id="ws-1",
        execution_id="exec-1",
        server_id=server_id,
        tool_name=tool_name,
        arguments=None,
        status=status,
        started_at=None,
        completed_at=None,
    )


@pytest.fixture
def mock_store():
    return MagicMock()


@pytest.fixture
def mock_metadata_store():
    store = MagicMock()
    store.get_datasets_by_ids = AsyncMock(return_value=[])
    return store


@pytest.fixture
def service(mock_store, mock_metadata_store):
    return LineageService(store=mock_store, metadata_store=mock_metadata_store)


class TestAssembleGraph:
    """Tests for _assemble_graph bipartite DAG construction."""

    def test_empty_graph_returns_root_only(self, service):
        """No invocations or edges produces graph with just the root node."""
        result = service._assemble_graph(
            root_id="ds-1",
            invocations=[],
            edges=[],
            metadata_by_id={},
        )

        assert result.root_id == "ds-1"
        assert len(result.nodes) == 1
        assert result.nodes[0].id == "ds-1"
        assert result.nodes[0].type == "dataset"
        assert len(result.edges) == 0

    def test_root_with_metadata(self, service):
        """Root node uses metadata when available."""
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            title="My Dataset",
            source="roots-geospatial-esri",
            status=DatasetStatus.COMPLETE,
        )

        result = service._assemble_graph(
            root_id="ds-1",
            invocations=[],
            edges=[],
            metadata_by_id={"ds-1": meta},
        )

        node = result.nodes[0]
        assert node.label == "My Dataset"
        assert node.source == "roots-geospatial-esri"
        assert node.status == "complete"
        assert node.structure == "structured"

    def test_single_invocation_with_input_and_output(self, service):
        """One invocation connecting input dataset to output dataset."""
        invocations = [
            InvocationRow(
                id="inv-1",
                workspace_id="ws-1",
                execution_id="exec-1",
                server_id="roots-geospatial-esri",
                tool_name="QueryFeatures",
                arguments={"layer": 5},
                status="complete",
                started_at=None,
                completed_at=None,
            )
        ]
        edges = [
            LineageEdgeRow(
                workspace_id="ws-1",
                invocation_id="inv-1",
                dataset_id="ds-input",
                direction="input",
            ),
            LineageEdgeRow(
                workspace_id="ws-1",
                invocation_id="inv-1",
                dataset_id="ds-output",
                direction="output",
            ),
        ]

        result = service._assemble_graph(
            root_id="ds-output",
            invocations=invocations,
            edges=edges,
            metadata_by_id={},
        )

        assert len(result.nodes) == 3  # ds-input, inv-inv-1, ds-output
        node_ids = {n.id for n in result.nodes}
        assert "ds-input" in node_ids
        assert "ds-output" in node_ids
        assert "inv-inv-1" in node_ids

        inv_node = next(n for n in result.nodes if n.id == "inv-inv-1")
        assert inv_node.type == "invocation"
        assert inv_node.tool_name == "QueryFeatures"
        assert inv_node.server_id == "roots-geospatial-esri"
        assert inv_node.arguments == {"layer": 5}

        assert len(result.edges) == 2
        edge_tuples = {(e.source, e.target) for e in result.edges}
        assert ("ds-input", "inv-inv-1") in edge_tuples
        assert ("inv-inv-1", "ds-output") in edge_tuples

    def test_fan_in_multiple_inputs(self, service):
        """Invocation with multiple input datasets."""
        invocations = [
            InvocationRow(
                id="join-1",
                workspace_id="ws-1",
                execution_id="exec-1",
                server_id="roots-geospatial-geoprocessing",
                tool_name="SpatialJoin",
                arguments=None,
                status="complete",
                started_at=None,
                completed_at=None,
            )
        ]
        edges = [
            _edge("ws-1", "join-1", "ds-a", "input"),
            _edge("ws-1", "join-1", "ds-b", "input"),
            _edge("ws-1", "join-1", "ds-c", "input"),
            _edge("ws-1", "join-1", "ds-out", "output"),
        ]

        result = service._assemble_graph("ds-out", invocations, edges, {})

        assert len(result.nodes) == 5  # 3 inputs + 1 invocation + 1 output
        inv_node = next(n for n in result.nodes if n.type == "invocation")
        assert inv_node.label == "SpatialJoin"

        input_edges = [e for e in result.edges if e.target == "inv-join-1"]
        assert len(input_edges) == 3

    def test_fan_out_multiple_outputs(self, service):
        """Invocation producing multiple output datasets."""
        invocations = [
            InvocationRow(
                id="split-1",
                workspace_id="ws-1",
                execution_id="exec-1",
                server_id="roots-platform-analytics",
                tool_name="SplitByRegion",
                arguments=None,
                status="complete",
                started_at=None,
                completed_at=None,
            )
        ]
        edges = [
            _edge("ws-1", "split-1", "ds-in", "input"),
            _edge("ws-1", "split-1", "ds-north", "output"),
            _edge("ws-1", "split-1", "ds-south", "output"),
        ]

        result = service._assemble_graph("ds-north", invocations, edges, {})

        output_edges = [e for e in result.edges if e.source == "inv-split-1"]
        assert len(output_edges) == 2

    def test_invocation_id_prefix_avoids_collision(self, service):
        """Invocation and dataset with same ID get distinct graph nodes."""
        invocations = [
            InvocationRow(
                id="tooluse_ABC",
                workspace_id="ws-1",
                execution_id=None,
                server_id="esri",
                tool_name="Query",
                arguments=None,
                status="complete",
                started_at=None,
                completed_at=None,
            )
        ]
        edges = [
            _edge("ws-1", "tooluse_ABC", "tooluse_ABC", "output"),
        ]

        result = service._assemble_graph("tooluse_ABC", invocations, edges, {})

        node_ids = {n.id for n in result.nodes}
        assert "tooluse_ABC" in node_ids  # dataset
        assert "inv-tooluse_ABC" in node_ids  # invocation
        assert len(result.nodes) == 2

    def test_arguments_dict_reaches_the_invocation_node(self, service):
        """The store yields decoded jsonb; the node carries it as-is."""
        invocations = [
            InvocationRow(
                id="inv-1",
                workspace_id="ws-1",
                execution_id=None,
                server_id="esri",
                tool_name="Query",
                arguments={"layer": 5, "name": "test"},
                status="complete",
                started_at=None,
                completed_at=None,
            )
        ]
        edges = [
            _edge("ws-1", "inv-1", "ds-1", "output"),
        ]

        result = service._assemble_graph("ds-1", invocations, edges, {})

        inv_node = next(n for n in result.nodes if n.type == "invocation")
        assert inv_node.arguments == {"layer": 5, "name": "test"}

    def test_chain_two_invocations(self, service):
        """A → inv1 → B → inv2 → C chain."""
        invocations = [
            InvocationRow(
                id="inv1",
                workspace_id="ws-1",
                execution_id="exec-1",
                server_id="esri",
                tool_name="Fetch",
                arguments=None,
                status="complete",
                started_at=None,
                completed_at=None,
            ),
            InvocationRow(
                id="inv2",
                workspace_id="ws-1",
                execution_id="exec-1",
                server_id="analytics",
                tool_name="Transform",
                arguments=None,
                status="complete",
                started_at=None,
                completed_at=None,
            ),
        ]
        edges = [
            _edge("ws-1", "inv1", "ds-a", "output"),
            _edge("ws-1", "inv2", "ds-a", "input"),
            _edge("ws-1", "inv2", "ds-b", "output"),
        ]

        result = service._assemble_graph("ds-b", invocations, edges, {})

        assert len(result.nodes) == 4  # ds-a, ds-b, inv-inv1, inv-inv2
        assert len(result.edges) == 3


class TestTransformation:
    """Dataset nodes carry the transformation that produced them.

    A reader finds a document extraction in the graph by the transformation the
    platform recorded (``textract_analysis``), the same signal ``ResolveCitations``
    trusts, rather than guessing from column names or node order.
    """

    @staticmethod
    def _meta(dataset_id, transformation=None, structure=DataStructure.STRUCTURED):
        return WorkspaceObjectMeta(
            id=dataset_id,
            workspace_id="ws-1",
            structure=structure,
            title=dataset_id,
            source="test",
            status=DatasetStatus.COMPLETE,
            transformation=transformation,
        )

    @staticmethod
    def _edge(invocation_id, dataset_id, direction):
        return LineageEdgeRow(
            workspace_id="ws-1",
            invocation_id=invocation_id,
            dataset_id=dataset_id,
            direction=direction,
        )

    def test_a_dataset_node_reports_its_transformation(self, service):
        invocations = [
            InvocationRow(
                id="inv-1",
                workspace_id="ws-1",
                execution_id=None,
                server_id="roots-text-documents",
                tool_name="AnalyzeDocument",
                arguments=None,
                status="complete",
                started_at=None,
                completed_at=None,
            )
        ]
        edges = [
            self._edge("inv-1", "doc", "input"),
            self._edge("inv-1", "chunks", "output"),
        ]

        result = service._assemble_graph(
            root_id="chunks",
            invocations=invocations,
            edges=edges,
            metadata_by_id={
                "doc": self._meta("doc", structure=DataStructure.BLOB),
                "chunks": self._meta("chunks", "textract_analysis"),
            },
        )

        by_id = {n.id: n for n in result.nodes}
        assert by_id["chunks"].transformation == "textract_analysis"
        assert by_id["doc"].transformation is None

    def test_the_root_node_reports_its_transformation(self, service):
        result = service._assemble_graph(
            root_id="chunks",
            invocations=[],
            edges=[],
            metadata_by_id={"chunks": self._meta("chunks", "textract_analysis")},
        )

        assert result.nodes[0].transformation == "textract_analysis"

    def test_no_metadata_means_no_transformation(self, service):
        result = service._assemble_graph(
            root_id="ds-1", invocations=[], edges=[], metadata_by_id={}
        )

        assert result.nodes[0].transformation is None


class TestRecordedArguments:
    """`record` bounds what a provenance row keeps of a call's arguments.

    Failed calls are recorded too, so a rejected save would otherwise write its
    whole authored document into the row.
    """

    async def test_oversized_string_values_are_elided(self, mock_metadata_store):
        store = MagicMock()
        store.record_invocation = AsyncMock(return_value=None)
        svc = LineageService(store=store, metadata_store=mock_metadata_store)
        content = "x" * 5_000

        await svc.record(
            workspace_id="ws-1",
            invocation_id="cedar-1",
            execution_id="exec-1",
            server_id="roots-platform-artifacts",
            tool_name="SaveArtifact",
            input_dataset_ids=[],
            output_dataset_ids=[],
            arguments={"content": content, "artifact_type": "html"},
        )

        recorded = store.record_invocation.await_args.kwargs["arguments"]
        assert recorded["content"] == f"<{len(content)} chars elided>"
        assert recorded["artifact_type"] == "html"

    async def test_small_arguments_pass_through(self, mock_metadata_store):
        store = MagicMock()
        store.record_invocation = AsyncMock(return_value=None)
        svc = LineageService(store=store, metadata_store=mock_metadata_store)
        args = {"layer": 0, "location": "POLYGON((0 0, 1 1, 1 0, 0 0))"}

        await svc.record(
            workspace_id="ws-1",
            invocation_id="cedar-1",
            execution_id="exec-1",
            server_id="roots-geospatial-esri-1",
            tool_name="ASAMeventsV1",
            input_dataset_ids=[],
            output_dataset_ids=["ds-1"],
            arguments=args,
        )

        assert store.record_invocation.await_args.kwargs["arguments"] == args


class TestProducingInvocationId:
    """`producing_invocation_id` — the write an object's provenance belongs to.

    Lets the artifact-lineage path attach parents to the tool call that already
    produced the object instead of minting a second invocation for one write.
    """

    async def test_delegates_to_the_store(self, mock_metadata_store):
        store = MagicMock()
        store.producing_invocation_id = AsyncMock(return_value="cedar-save")
        svc = LineageService(store=store, metadata_store=mock_metadata_store)

        found = await svc.producing_invocation_id(["ws-1"], "doc-1")

        assert found == "cedar-save"
        store.producing_invocation_id.assert_awaited_once_with(["ws-1"], "doc-1")

    async def test_none_when_no_producer_recorded(self, mock_metadata_store):
        """Recording is best-effort, so an object can have no producer row."""
        store = MagicMock()
        store.producing_invocation_id = AsyncMock(return_value=None)
        svc = LineageService(store=store, metadata_store=mock_metadata_store)

        assert await svc.producing_invocation_id(["ws-1"], "doc-1") is None


class TestReadDatasetIds:
    """`read_dataset_ids` — the deterministic parents of an authored document.

    The objects whose data the session actually READ, recorded when it was handed
    back. Because that is a stored fact rather than a shape inferred from the
    dataflow, this needs no special case for query inputs, failed calls or the
    save itself — none of them read anything.
    """

    @pytest.fixture
    def service_with_reads(self, mock_metadata_store):
        """A service whose store returns a fixed set of recorded reads."""

        def make(read_ids):
            store = MagicMock()
            store.get_read_dataset_ids = AsyncMock(return_value=list(read_ids))
            return LineageService(store=store, metadata_store=mock_metadata_store)

        return make

    async def test_returns_the_recorded_reads_in_order(self, service_with_reads):
        svc = service_with_reads(["ds-q1", "ds-q2"])
        assert await svc.read_dataset_ids(["ws-1"], ["exec-1"]) == ["ds-q1", "ds-q2"]

    async def test_dedupes_preserving_first_read_order(self, service_with_reads):
        """A result read twice is one source, at the position it was first read."""
        svc = service_with_reads(["ds-b", "ds-a", "ds-b"])
        assert await svc.read_dataset_ids(["ws-1"], ["exec-1"]) == ["ds-b", "ds-a"]

    async def test_exclude_drops_the_document_itself(self, service_with_reads):
        svc = service_with_reads(["ds-a", "doc-1"])
        sources = await svc.read_dataset_ids(["ws-1"], ["exec-1"], exclude="doc-1")
        assert sources == ["ds-a"]

    async def test_nothing_read_returns_empty(self, service_with_reads):
        """A document authored from prose alone read nothing — truthful []."""
        svc = service_with_reads([])
        assert await svc.read_dataset_ids(["ws-1"], ["exec-1"]) == []

    async def test_no_execution_ids_returns_empty(self, service_with_reads):
        svc = service_with_reads(["ds-a"])
        assert await svc.read_dataset_ids(["ws-1"], []) == []

    async def test_scopes_the_lookup_to_the_given_executions(self, service_with_reads):
        svc = service_with_reads(["ds-a"])
        await svc.read_dataset_ids(["ws-1", "ws-2"], ["exec-0", "exec-1"])
        svc._store.get_read_dataset_ids.assert_awaited_once_with(
            ["ws-1", "ws-2"], ["exec-0", "exec-1"]
        )


def _own_meta(dataset_id: str) -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id="ws-1",
        structure=DataStructure.STRUCTURED,
        source="test",
        title=dataset_id,
        status=DatasetStatus.COMPLETE,
    )


class TestElidesDatasetsOutsideTheWorkspace:
    """A dataset with no catalogue record in the caller's workspace is elided.

    An edge recorded in the caller's workspace can name a dataset that lives in
    another one (an input read before reads were confined, or a copy's source).
    Drawing it, even as a bare id, would name another workspace's
    object; a deleted object is elided too, since its owner cannot be told.
    """

    @pytest.fixture
    def edges(self):
        return [
            _edge("ws-1", "inv-1", "ds-foreign", "input"),
            _edge("ws-1", "inv-1", "ds-own", "output"),
        ]

    async def test_lineage_graph_drops_the_foreign_node_and_its_edge(
        self, service, mock_store, mock_metadata_store, edges
    ):
        mock_store.get_lineage_for_dataset = AsyncMock(
            return_value=([_invocation("inv-1", "roots-platform-analytics")], edges)
        )
        mock_metadata_store.get_datasets_by_ids = AsyncMock(
            return_value=[_own_meta("ds-own")]
        )

        graph = await service.get_lineage_graph(["ws-1"], "ds-own")

        node_ids = {n.id for n in graph.nodes}
        assert node_ids == {"ds-own", "inv-inv-1"}
        assert all("ds-foreign" not in (e.source, e.target) for e in graph.edges)
        mock_metadata_store.get_datasets_by_ids.assert_awaited_once()
        assert mock_metadata_store.get_datasets_by_ids.await_args.args[0] == ["ws-1"]

    async def test_execution_graph_drops_the_foreign_node(
        self, service, mock_store, mock_metadata_store, edges
    ):
        mock_store.get_invocations_for_execution = AsyncMock(
            return_value=([_invocation("inv-1", "roots-platform-analytics")], edges)
        )
        mock_metadata_store.get_datasets_by_ids = AsyncMock(
            return_value=[_own_meta("ds-own")]
        )

        graph = await service.get_execution_graph(["ws-1"], "exec-1")

        assert "ds-foreign" not in {n.id for n in graph.nodes}
        assert [(e.source, e.target) for e in graph.edges] == [("inv-inv-1", "ds-own")]

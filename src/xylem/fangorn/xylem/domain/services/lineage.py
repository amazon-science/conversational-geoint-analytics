"""Dataset lineage graph service.

Assembles a bipartite DAG (dataset nodes + invocation nodes) from the
tool_invocations and dataset_lineage tables, and answers "where did this
document's figures come from" from dataset_reads — the objects whose data a call
actually handed back.
"""

from __future__ import annotations

from fangorn.heartwood.logging import logger
from fangorn.xylem.domain.interfaces import LineageStore, WorkspaceMetadataStore
from fangorn.xylem.domain.models.lineage import (
    INVOCATION_COMPLETE,
    InvocationRow,
    LineageEdge,
    LineageEdgeRow,
    LineageGraphResponse,
    LineageNode,
)

__all__ = [
    "LineageEdge",
    "LineageGraphResponse",
    "LineageNode",
    "LineageService",
]


# Cap on a single string argument value kept on a provenance row. An argument
# can be a whole authored document or a base64 frame; the row only has to
# identify the call, and a REJECTED save would otherwise write its entire
# payload here (failed calls are recorded too).
_MAX_RECORDED_ARG_CHARS = 2_000


def _bounded_arguments(arguments: dict | None) -> dict | None:
    """Elide oversized string values from the arguments kept on a lineage row."""
    if not arguments:
        return arguments
    bounded: dict = {}
    for key, value in arguments.items():
        if isinstance(value, str) and len(value) > _MAX_RECORDED_ARG_CHARS:
            bounded[key] = f"<{len(value)} chars elided>"
        else:
            bounded[key] = value
    return bounded


class LineageService:
    """Builds lineage graphs from tool invocations and dataset edges.

    Depends only on domain ports (LineageStore for the graph, the metadata
    store for dataset hydration) — no persistence detail leaks in.
    """

    def __init__(
        self,
        store: LineageStore,
        metadata_store: WorkspaceMetadataStore,
    ):
        self._store = store
        self._metadata_store = metadata_store

    async def record(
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
        """Record a tool invocation with its dataset edges and its reads.

        ``read_dataset_ids`` are the objects whose data this call handed back to
        its caller — the fact an authored document's provenance is derived from.
        """
        await self._store.record_invocation(
            workspace_id=workspace_id,
            invocation_id=invocation_id,
            execution_id=execution_id,
            server_id=server_id,
            tool_name=tool_name,
            input_dataset_ids=input_dataset_ids,
            output_dataset_ids=output_dataset_ids,
            arguments=_bounded_arguments(arguments),
            status=status,
            read_dataset_ids=read_dataset_ids,
        )

    async def producing_invocation_id(
        self,
        workspace_ids: list[str],
        dataset_id: str,
    ) -> str | None:
        """Id of the invocation already recorded as producing a dataset.

        Lets a caller attach edges to the tool call that made the object instead
        of minting a second invocation for the same write. ``None`` when no
        producer was recorded (lineage recording is best-effort).
        """
        return await self._store.producing_invocation_id(workspace_ids, dataset_id)

    async def read_dataset_ids(
        self,
        workspace_ids: list[str],
        execution_ids: list[str],
        *,
        exclude: str | None = None,
    ) -> list[str]:
        """Dataset ids an authored document DREW FROM across the given executions.

        The objects whose data those executions actually READ — recorded when the
        data was handed back, so provenance is a stored fact rather than a shape
        inferred from the dataflow. That is why this is a plain lookup: a query
        reads its own result, a failed call reads nothing, and a save reads
        nothing, so none of those need a special case here.

        Pass every execution id of the chat session (not just the save turn's) so
        a document authored in a later turn still credits data from earlier ones.
        ``exclude`` drops one id (the document's own). ``[]`` when the session
        read nothing — a document authored from prose alone.
        """
        if not execution_ids:
            return []
        read_ids = await self._store.get_read_dataset_ids(workspace_ids, execution_ids)

        seen: set[str] = set()
        sources: list[str] = []
        for ds_id in read_ids:
            if not ds_id or ds_id == exclude or ds_id in seen:
                continue
            seen.add(ds_id)
            sources.append(ds_id)
        return sources

    async def get_lineage_graph(
        self,
        workspace_ids: list[str],
        dataset_id: str,
        direction: str = "both",
        depth: int = 10,
    ) -> LineageGraphResponse:
        """Build the lineage graph centered on a dataset.

        Dataset nodes with no catalogue record in ``workspace_ids`` are elided
        (see :meth:`_visible_edges`).
        """
        invocations, edges = await self._store.get_lineage_for_dataset(
            workspace_ids, dataset_id, direction, depth
        )

        dataset_ids = {dataset_id}
        for edge in edges:
            dataset_ids.add(edge.dataset_id)

        metadata_by_id = await self._batch_fetch_metadata(workspace_ids, dataset_ids)
        edges = self._visible_edges(edges, metadata_by_id)

        return self._assemble_graph(dataset_id, invocations, edges, metadata_by_id)

    async def get_execution_graph(
        self,
        workspace_ids: list[str],
        execution_id: str,
    ) -> LineageGraphResponse:
        """Build the lineage graph for an entire execution session.

        Dataset nodes outside ``workspace_ids`` are elided, as in
        :meth:`get_lineage_graph`.
        """
        invocations, edges = await self._store.get_invocations_for_execution(
            workspace_ids, [execution_id]
        )

        dataset_ids: set[str] = set()
        for edge in edges:
            dataset_ids.add(edge.dataset_id)

        metadata_by_id = await self._batch_fetch_metadata(workspace_ids, dataset_ids)
        edges = self._visible_edges(edges, metadata_by_id)

        return self._assemble_graph(execution_id, invocations, edges, metadata_by_id)

    @staticmethod
    def _visible_edges(
        edges: list[LineageEdgeRow],
        metadata_by_id: dict,
    ) -> list[LineageEdgeRow]:
        """Drop edges to datasets with no catalogue record in the workspace.

        An edge is recorded in the caller's workspace, but the dataset it names
        need not live there: an input read from another workspace before reads
        were confined to the caller's own, or a copy's source. Its id is
        another workspace's identifier, so the node is elided rather than drawn
        as a bare id. A dataset deleted since the edge was recorded is elided
        too: once its record is gone there is no telling which workspace it
        belonged to. The invocation nodes stay; they are the caller's own.
        """
        return [edge for edge in edges if edge.dataset_id in metadata_by_id]

    async def _batch_fetch_metadata(
        self,
        workspace_ids: list[str],
        dataset_ids: set[str],
    ) -> dict:
        """Fetch metadata for specific datasets in the graph."""
        if not dataset_ids:
            return {}

        datasets = await self._metadata_store.get_datasets_by_ids(
            workspace_ids, list(dataset_ids)
        )

        result = {ds.id: ds for ds in datasets}

        logger.debug(
            f"Fetched metadata for {len(result)}/{len(dataset_ids)} lineage datasets"
        )
        return result

    def _assemble_graph(
        self,
        root_id: str,
        invocations: list[InvocationRow],
        edges: list[LineageEdgeRow],
        metadata_by_id: dict,
    ) -> LineageGraphResponse:
        """Build bipartite graph from invocations and edges.

        Invocation node IDs are prefixed with 'inv-' to avoid collisions
        with dataset IDs (tool_call_id is used as both the invocation ID
        and the output dataset ID in this system).
        """
        nodes: dict[str, LineageNode] = {}
        graph_edges: list[LineageEdge] = []

        for inv in invocations:
            node_id = f"inv-{inv.id}"
            short_tool = inv.tool_name.split(".")[-1] if inv.tool_name else "unknown"
            nodes[node_id] = LineageNode(
                id=node_id,
                type="invocation",
                label=short_tool,
                server_id=inv.server_id,
                tool_name=inv.tool_name,
                arguments=inv.arguments,
                execution_id=inv.execution_id,
                status=inv.status,
                started_at=inv.started_at.isoformat() if inv.started_at else None,
                completed_at=(
                    inv.completed_at.isoformat() if inv.completed_at else None
                ),
            )

        for edge in edges:
            ds_id = edge.dataset_id
            inv_node_id = f"inv-{edge.invocation_id}"

            if ds_id not in nodes:
                meta = metadata_by_id.get(ds_id)
                nodes[ds_id] = LineageNode(
                    id=ds_id,
                    type="dataset",
                    label=meta.title if meta else ds_id,
                    dataset_id=ds_id,
                    workspace_id=meta.workspace_id if meta else None,
                    status=meta.status.value if meta and meta.status else None,
                    structure=(
                        meta.structure.value if meta and meta.structure else None
                    ),
                    source=meta.source if meta else None,
                    is_spatial=meta.is_spatial if meta else False,
                    transformation=meta.transformation if meta else None,
                    execution_id=meta.execution_id if meta else None,
                )

            if edge.direction == "input":
                graph_edges.append(LineageEdge(source=ds_id, target=inv_node_id))
            else:
                graph_edges.append(LineageEdge(source=inv_node_id, target=ds_id))

        if root_id not in nodes:
            meta = metadata_by_id.get(root_id)
            if meta:
                nodes[root_id] = LineageNode(
                    id=root_id,
                    type="dataset",
                    label=meta.title,
                    dataset_id=root_id,
                    workspace_id=meta.workspace_id,
                    status=meta.status.value if meta.status else None,
                    structure=meta.structure.value if meta.structure else None,
                    source=meta.source,
                    is_spatial=meta.is_spatial,
                    transformation=meta.transformation,
                    execution_id=meta.execution_id,
                )
            else:
                nodes[root_id] = LineageNode(
                    id=root_id,
                    type="dataset",
                    label=root_id,
                    dataset_id=root_id,
                )

        return LineageGraphResponse(
            root_id=root_id,
            nodes=list(nodes.values()),
            edges=graph_edges,
        )

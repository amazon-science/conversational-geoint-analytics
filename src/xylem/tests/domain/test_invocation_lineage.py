"""What a tool call records: its dataflow, its status, and what it handed back.

Two things are pinned here. Recording lineage inside the "did this persist a
dataset?" branch left failed and empty calls out of the graph entirely, so a turn
that got a 400 from three sources read back as a clean run. And an authored
document's provenance is built from what a call DELIVERED (its rows, or the
datasets a read-only tool answered about), not from the call's dataflow — a query
reads its own result, not the table it scanned.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import types

from fangorn.heartwood.enums import ContentLabels
from fangorn.heartwood.models import (
    ServerRegistration,
    ToolAnnotations,
    ToolCallMeta,
    ToolDefinition,
    TransportType,
)
from fangorn.heartwood.utils.constants import INTROSPECTION_SERVER_ID
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import ServerUnreachableError
from fangorn.xylem.domain.models import ToolResultPersistence
from fangorn.xylem.domain.services.dataset_resolver import DatasetReferenceResolver
from fangorn.xylem.domain.services.invocation import InvocationService
from fangorn.xylem.domain.services.result_persister import ToolResultPersister

pytestmark = pytest.mark.asyncio

_SERVER_ID = "roots-geospatial-esri-1"
_TOOL_NAME = "ASAMeventsV1"


def _context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id="ws-1",
        auth_token="tok",
        execution_id="exec-1",
    )


def _meta() -> ToolCallMeta:
    return ToolCallMeta(
        execution_id="exec-1",
        workspace_id="ws-1",
        tool_call_id="cedar-1",
        tool_name=f"{_SERVER_ID}.{_TOOL_NAME}",
    )


def _tool_result(*, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text="no features found")],
        isError=is_error,
    )


def _service(
    *,
    tool_result: types.CallToolResult,
    persisted: ToolResultPersistence | None = None,
    parents: list[str] | None = None,
    server_id: str = _SERVER_ID,
) -> InvocationService:
    """An InvocationService wired with fakes and an AsyncMock lineage service."""
    registration = ServerRegistration(
        id=server_id,
        name="Fake",
        endpoint="http://localhost:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )
    registry = MagicMock()
    registry.get_server = AsyncMock(return_value=registration)
    registry.list_tools = AsyncMock(
        return_value=[
            ToolDefinition(name=_TOOL_NAME, server_id=server_id, description="d")
        ]
    )
    registry.put_server = AsyncMock()
    registry_service = MagicMock()
    registry_service.registry = registry
    registry_service.failure_threshold = 3

    connector = MagicMock()
    connector.invoke_tool = AsyncMock(return_value=tool_result)

    resolver = MagicMock()
    resolver.resolve_arguments = AsyncMock(side_effect=lambda args, *a, **kw: args)
    resolver.extract_parent_ids = MagicMock(return_value=list(parents or []))

    persister = MagicMock()
    persister.persist = AsyncMock(return_value=persisted)

    service = InvocationService(
        registry_service=registry_service,
        connector=connector,
        catalogue=None,
        resolver=resolver,
        persister=persister,
    )
    service.lineage = AsyncMock()
    return service


async def _invoke(service: InvocationService, server_id: str = _SERVER_ID):
    return await service.invoke_tool(
        qualified_name=f"{server_id}_{_TOOL_NAME}",
        arguments={"layer": 0},
        context=_context(),
        tool_call_meta=_meta(),
    )


class TestReadsDelivered:
    """What a call handed back is recorded, so provenance is not inferred.

    A query READS its own result, not the table it scanned — crediting the inputs
    is what drew a report as if it came straight off raw data.
    """

    def _tool(self, *, read_only: bool) -> ToolDefinition:
        return ToolDefinition(
            name=_TOOL_NAME,
            server_id=_SERVER_ID,
            description="d",
            annotations=ToolAnnotations(read_only_hint=read_only),
        )

    async def test_inline_rows_credit_the_object_they_belong_to(self):
        """analytics.sql hands back its RESULT's rows — that is what was read."""
        reads = InvocationService._reads_delivered(
            tool=self._tool(read_only=False),
            persisted=ToolResultPersistence(
                datastore_ref="ds-result",
                artifact={"id": "ds-result"},
            ),
            delivered_rows=True,
            parent_dataset_ids=["ds-raw"],
            is_error=False,
        )
        assert reads == ["ds-result"]

    async def test_a_read_only_tool_credits_the_datasets_it_was_given(self):
        """SummarizeDataset returns an answer ABOUT its input and persists nothing."""
        reads = InvocationService._reads_delivered(
            tool=self._tool(read_only=True),
            persisted=None,
            delivered_rows=False,
            parent_dataset_ids=["ds-raw"],
            is_error=False,
        )
        assert reads == ["ds-raw"]

    async def test_a_fetch_that_only_persists_reads_nothing(self):
        """A feature query hands back a receipt, not rows — nothing was read."""
        reads = InvocationService._reads_delivered(
            tool=self._tool(read_only=False),
            persisted=ToolResultPersistence(
                datastore_ref="ds-raw", artifact={"id": "ds-raw"}
            ),
            delivered_rows=False,
            parent_dataset_ids=[],
            is_error=False,
        )
        assert reads == []

    async def test_rows_without_a_catalogue_record_credit_nothing(self):
        """Rows survive a failed catalogue write, but there is no node to credit.

        A read edge needs a datastore_ref to attach to; crediting nothing is
        correct here, and asserting it keeps a failed write from silently
        inventing provenance.
        """
        reads = InvocationService._reads_delivered(
            tool=self._tool(read_only=False),
            persisted=None,
            delivered_rows=True,
            parent_dataset_ids=["ds-raw"],
            is_error=False,
        )
        assert reads == []

    async def test_a_zero_row_delivery_still_credits_the_read(self):
        """An empty result is an answer, not an absence.

        The tool handed its output back, so the object those rows belong to was
        read. Pinned because the predicate is "a DATA block was present", not "it
        was non-empty" — a truthiness check here would silently drop the edge.
        """
        reads = InvocationService._reads_delivered(
            tool=self._tool(read_only=False),
            persisted=ToolResultPersistence(
                datastore_ref="ds-result", artifact={"id": "ds-result"}
            ),
            delivered_rows=True,
            parent_dataset_ids=["ds-raw"],
            is_error=False,
        )
        assert reads == ["ds-result"]

    async def test_a_failed_call_reads_nothing(self):
        reads = InvocationService._reads_delivered(
            tool=self._tool(read_only=True),
            persisted=None,
            delivered_rows=False,
            parent_dataset_ids=["ds-raw"],
            is_error=True,
        )
        assert reads == []


class TestFailedAndEmptyCallsAreRecorded:
    async def test_failed_call_records_with_failed_status(self):
        """A tool that errored is the single most useful thing to see in a graph."""
        service = _service(tool_result=_tool_result(is_error=True), parents=["ds-a"])

        response = await _invoke(service)

        assert response.is_error is True
        service.lineage.record.assert_awaited_once()
        kwargs = service.lineage.record.await_args.kwargs
        assert kwargs["status"] == "failed"
        assert kwargs["invocation_id"] == "cedar-1"
        assert kwargs["server_id"] == _SERVER_ID
        assert kwargs["tool_name"] == _TOOL_NAME
        # It consumed a dataset and produced none — both facts are edges.
        assert kwargs["input_dataset_ids"] == ["ds-a"]
        assert kwargs["output_dataset_ids"] == []

    async def test_successful_call_that_produced_nothing_is_recorded(self):
        """An empty fetch completed — it just has no output edge."""
        service = _service(tool_result=_tool_result(), persisted=None)

        await _invoke(service)

        kwargs = service.lineage.record.await_args.kwargs
        assert kwargs["status"] == "complete"
        assert kwargs["output_dataset_ids"] == []

    async def test_persisted_call_still_records_its_output_edge(self):
        """The pre-existing case must be unchanged: declared parents → output."""
        service = _service(
            tool_result=_tool_result(),
            persisted=ToolResultPersistence(
                datastore_ref="ds-out",
                declared_parents=["ds-declared"],
                artifact={"id": "ds-out", "title": "Result"},
            ),
            parents=["ds-from-args"],
        )

        response = await _invoke(service)

        assert response.datastore_ref == "ds-out"
        kwargs = service.lineage.record.await_args.kwargs
        assert kwargs["status"] == "complete"
        assert kwargs["input_dataset_ids"] == ["ds-declared"]
        assert kwargs["output_dataset_ids"] == ["ds-out"]

    async def test_an_empty_data_block_credits_the_read_through_the_real_path(self):
        """The whole path, not just the predicate: a DATA block of ``[]`` credits.

        ``TestReadsDelivered`` passes ``delivered_rows`` as a literal, so it
        cannot see the call site that computes it. A truthiness check there
        (``bool(response.data)``) would pass every test in that class and drop
        this edge, which is the mapping this one pins.
        """
        service = _service(
            tool_result=types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text",
                        text="[]",
                        annotations=types.Annotations(
                            audience=["assistant"], label=ContentLabels.DATA.value
                        ),
                    ),
                ],
                isError=False,
            ),
            persisted=ToolResultPersistence(
                datastore_ref="ds-result", artifact={"id": "ds-result"}
            ),
        )

        response = await _invoke(service)

        assert response.data == []
        kwargs = service.lineage.record.await_args.kwargs
        assert kwargs["read_dataset_ids"] == ["ds-result"]

    async def test_document_argument_becomes_the_lineage_input(self):
        """AnalyzeDocument's source document gets an edge to its extracted blocks.

        The tool declares no parents. The edge comes from the `document`
        argument through the real `extract_parent_ids`, end to end through a
        real persister, so a regression in either breaks this.
        """
        output = {
            "id": "cedar-1",
            "workspace_id": "ws-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "title": "Report blocks",
            "location": "s3://bucket/xylem/ws-1/roots-text-documents/cedar-1.parquet",
            "table_format": "parquet",
            "provenance": {
                "source": "roots-text-documents",
                "transformation": "textract_analysis",
            },
        }
        annotations = types.Annotations(audience=["user"])
        annotations.label = "dataset"
        content = types.TextContent(
            type="text", text=json.dumps(output), annotations=annotations
        )
        service = _service(
            tool_result=types.CallToolResult(content=[content], isError=False),
        )
        service.resolver.extract_parent_ids = (
            DatasetReferenceResolver.extract_parent_ids
        )
        service.persister = ToolResultPersister(catalogue=AsyncMock())

        await service.invoke_tool(
            qualified_name=f"{_SERVER_ID}_{_TOOL_NAME}",
            arguments={"document": "doc-1", "output_title": "Report blocks"},
            context=_context(),
            tool_call_meta=_meta(),
        )

        kwargs = service.lineage.record.await_args.kwargs
        assert kwargs["input_dataset_ids"] == ["doc-1"]
        assert kwargs["output_dataset_ids"] == ["cedar-1"]

    async def test_introspection_calls_are_not_recorded(self):
        """Workspace introspection (search, schema) is not dataflow — no node."""
        service = _service(
            tool_result=_tool_result(), server_id=INTROSPECTION_SERVER_ID
        )

        await _invoke(service, server_id=INTROSPECTION_SERVER_ID)

        service.lineage.record.assert_not_awaited()

    async def test_the_streaming_path_records_too(self):
        """Effect tools invoke over the streaming path, which recorded nothing.

        A dataset produced by a streamed tool had no producing invocation in the
        graph at all — the same hole, on the other entry point.
        """
        service = _service(tool_result=_tool_result(), parents=["ds-a"])

        events = [
            event
            async for event in service.invoke_tool_stream(
                qualified_name=f"{_SERVER_ID}_{_TOOL_NAME}",
                arguments={"layer": 0},
                context=_context(),
                tool_call_meta=_meta(),
            )
        ]

        assert events, "streaming invoke yielded nothing"
        service.lineage.record.assert_awaited_once()
        kwargs = service.lineage.record.await_args.kwargs
        assert kwargs["invocation_id"] == "cedar-1"
        assert kwargs["input_dataset_ids"] == ["ds-a"]

    async def test_introspection_is_neither_persisted_nor_recorded_on_either_path(
        self,
    ):
        """Introspection output is not a workspace object and not dataflow.

        The streaming path was a copy that had lost this rule too, so search and
        schema results were persisted into the catalogue from that entry point.
        """
        plain = _service(tool_result=_tool_result(), server_id=INTROSPECTION_SERVER_ID)
        await _invoke(plain, server_id=INTROSPECTION_SERVER_ID)
        plain.persister.persist.assert_not_awaited()
        plain.lineage.record.assert_not_awaited()

        streamed = _service(
            tool_result=_tool_result(), server_id=INTROSPECTION_SERVER_ID
        )
        async for _ in streamed.invoke_tool_stream(
            qualified_name=f"{INTROSPECTION_SERVER_ID}_{_TOOL_NAME}",
            arguments={"layer": 0},
            context=_context(),
            tool_call_meta=_meta(),
        ):
            pass
        streamed.persister.persist.assert_not_awaited()
        streamed.lineage.record.assert_not_awaited()

    async def test_an_unreachable_server_is_degraded_on_either_path(self):
        """A dead server must leave rotation, whichever entry point found it dead.

        The streaming path never degraded health, so an unreachable server stayed
        healthy for every other caller.
        """
        for streaming in (False, True):
            service = _service(tool_result=_tool_result())
            service.connector.invoke_tool = AsyncMock(
                side_effect=ServerUnreachableError("roots-geospatial-esri-1", "boom")
            )

            with pytest.raises(ServerUnreachableError):
                if streaming:
                    async for _ in service.invoke_tool_stream(
                        qualified_name=f"{_SERVER_ID}_{_TOOL_NAME}",
                        arguments={"layer": 0},
                        context=_context(),
                        tool_call_meta=_meta(),
                    ):
                        pass
                else:
                    await _invoke(service)

            put = service.registry_service.registry.put_server
            put.assert_awaited()
            degraded = put.await_args.args[0]
            assert degraded.consecutive_failures == 1, (
                f"streaming={streaming}: failure not counted"
            )

    async def test_recording_failure_does_not_break_the_call(self):
        """Lineage stays best-effort: the tool result reaches the caller anyway."""
        service = _service(tool_result=_tool_result())
        service.lineage.record = AsyncMock(side_effect=RuntimeError("no column"))

        response = await _invoke(service)

        assert response.is_error is False

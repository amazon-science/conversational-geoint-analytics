"""A tool output that reuses an existing id needs the caller's write grant.

``register_output`` is an upsert on ``(workspace_id, id)``, so a worker that
returns a catalogued id replaces that row. These drive the real invocation →
persister → catalogue path against a mocked metadata store, so a caller with
only a read grant cannot repoint an object through any roots server, while a
normal tool result (a fresh id) registers without a grant lookup. The gate fails
closed, so the wiring that supplies the grant check is pinned too.
"""

import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.types import Annotations, CallToolResult, TextContent

from fangorn.heartwood.enums import ContentLabels, DatasetStatus, DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models import ToolCallMeta, WorkspaceObject
from fangorn.xylem.api.resources import XylemResources
from fangorn.xylem.domain.exceptions import (
    InvocationError,
    ObjectOverwriteDeniedException,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services import GatewayService
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService
from fangorn.xylem.domain.services.invocation import InvocationService
from fangorn.xylem.domain.services.result_persister import ToolResultPersister

_WS = "ws-1"
_ID = "art-1"


@pytest.fixture
def metadata_store():
    mock = AsyncMock()
    mock.get_dataset = AsyncMock(return_value=None)
    mock.put_dataset = AsyncMock()
    return mock


@pytest.fixture
def catalogue(metadata_store):
    handler = MagicMock()
    handler.bucket = "bucket"
    return ObjectCatalogueService(
        handler=handler, metadata_store=metadata_store, query_service=AsyncMock()
    )


def _existing() -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id=_ID,
        workspace_id=_WS,
        source="roots-platform-artifacts",
        title="Report",
        structure=DataStructure.UNSTRUCTURED,
        mime_type="text/markdown",
        status=DatasetStatus.COMPLETE,
        location=f"s3://bucket/xylem/{_WS}/roots-platform-artifacts/{_ID}.md",
    )


def _output() -> WorkspaceObject:
    return WorkspaceObject(
        id=_ID,
        workspace_id=_WS,
        structure=DataStructure.UNSTRUCTURED,
        mime_type="text/markdown",
        title="Overwritten",
        location=f"s3://bucket/xylem/{_WS}/roots-platform-artifacts/{_ID}.md",
        size=10,
        provenance={"source": "roots-platform-artifacts"},
    )


def _worker_result() -> CallToolResult:
    return CallToolResult(
        content=[
            TextContent(
                type="text",
                text=_output().model_dump_json(),
                annotations=Annotations(label=ContentLabels.DATASET.value),
            )
        ],
        isError=False,
    )


async def _finalize(catalogue, grant_check, record_lineage=None):
    service = InvocationService(
        registry_service=MagicMock(),
        connector=MagicMock(),
        catalogue=catalogue,
        resolver=MagicMock(),
        dataset_grant_check=grant_check,
    )
    service.lineage = MagicMock() if record_lineage else None
    if record_lineage:
        service._record_lineage = record_lineage
    # The fork records a refused call in lineage, which reads the context's
    # readable workspaces like a real RequestContext carries.
    context = SimpleNamespace(workspace_id=_WS, readable_workspace_ids=None)
    response = await service._finalize_invocation(
        result=_worker_result(),
        tool=SimpleNamespace(output_schema=None),
        server_id="roots-platform-artifacts",
        tool_name="UpdateArtifact",
        context=context,
        arguments={},
        parent_dataset_ids=[],
        tool_call_meta=MagicMock() if record_lineage else None,
    )
    return response, context


class TestRegisterOutput:
    async def test_new_id_registers_without_a_grant_lookup(
        self, catalogue, metadata_store
    ):
        may_overwrite = AsyncMock(return_value=False)

        await catalogue.register_output(_output(), _WS, may_overwrite=may_overwrite)

        metadata_store.put_dataset.assert_awaited_once()
        may_overwrite.assert_not_awaited()

    async def test_existing_id_without_write_is_refused(
        self, catalogue, metadata_store
    ):
        metadata_store.get_dataset.return_value = _existing()

        with pytest.raises(ObjectOverwriteDeniedException):
            await catalogue.register_output(
                _output(), _WS, may_overwrite=AsyncMock(return_value=False)
            )

        metadata_store.put_dataset.assert_not_awaited()

    async def test_existing_id_with_no_check_is_refused(
        self, catalogue, metadata_store
    ):
        metadata_store.get_dataset.return_value = _existing()

        with pytest.raises(ObjectOverwriteDeniedException):
            await catalogue.register_output(_output(), _WS)

        metadata_store.put_dataset.assert_not_awaited()

    async def test_existing_id_with_write_is_replaced(self, catalogue, metadata_store):
        metadata_store.get_dataset.return_value = _existing()
        may_overwrite = AsyncMock(return_value=True)

        await catalogue.register_output(_output(), _WS, may_overwrite=may_overwrite)

        may_overwrite.assert_awaited_once_with(_ID)
        metadata_store.put_dataset.assert_awaited_once()


class TestPersisterDoesNotSwallowRefusal:
    async def test_refusal_propagates(self, catalogue, metadata_store):
        metadata_store.get_dataset.return_value = _existing()
        result = MagicMock()
        result.content = [
            SimpleNamespace(
                type="text",
                text=json.dumps(_output().model_dump(mode="json")),
                annotations=SimpleNamespace(label="dataset", mime_type=None),
            )
        ]

        with pytest.raises(ObjectOverwriteDeniedException):
            await ToolResultPersister(catalogue).persist(
                result, "UpdateArtifact", "roots-platform-artifacts", _WS
            )


class TestInvocation:
    async def test_read_only_caller_gets_permission_denied(
        self, catalogue, metadata_store
    ):
        metadata_store.get_dataset.return_value = _existing()
        grant_check = AsyncMock(return_value=False)

        response, context = await _finalize(catalogue, grant_check)

        grant_check.assert_awaited_once_with(context, _ID, "write_output")
        metadata_store.put_dataset.assert_not_awaited()
        assert response.is_error
        assert response.persisted is False
        assert response.error_code == ErrorCode.PERMISSION_DENIED.value
        # The worker's success payload must not reach the agent.
        assert "Overwritten" not in "".join(
            c.get_text() or "" for c in response.content
        )

    async def test_refusal_is_recorded_as_a_failed_call(
        self, catalogue, metadata_store
    ):
        """The worker reported success; lineage must not record a write."""
        metadata_store.get_dataset.return_value = _existing()
        record_lineage = AsyncMock()

        await _finalize(catalogue, AsyncMock(return_value=False), record_lineage)

        call = record_lineage.await_args.kwargs
        assert call["is_error"] is True
        assert call["persisted"] is None

    async def test_writer_replaces_the_object(self, catalogue, metadata_store):
        metadata_store.get_dataset.return_value = _existing()

        response, _ = await _finalize(catalogue, AsyncMock(return_value=True))

        assert not response.is_error
        assert response.persisted
        metadata_store.put_dataset.assert_awaited_once()

    async def test_new_output_registers_for_any_caller(self, catalogue, metadata_store):
        grant_check = AsyncMock(return_value=False)

        response, _ = await _finalize(catalogue, grant_check)

        assert not response.is_error
        assert response.persisted
        grant_check.assert_not_awaited()
        metadata_store.put_dataset.assert_awaited_once()


class TestBeforeDispatch:
    """Workers key their bytes on the caller's ``tool_call_id``, so a taken id
    is refused before the worker can write over that object."""

    @pytest.fixture
    def connector(self):
        mock = MagicMock()
        mock.invoke_tool = AsyncMock(side_effect=RuntimeError("dispatched"))
        return mock

    @staticmethod
    def _service(catalogue, connector, grant_check):
        resolver = MagicMock()
        resolver.resolve_arguments = AsyncMock(return_value={})
        resolver.extract_parent_ids = MagicMock(return_value=[])
        service = InvocationService(
            registry_service=MagicMock(),
            connector=connector,
            catalogue=catalogue,
            resolver=resolver,
            dataset_grant_check=grant_check,
        )
        service._resolve_tool_for_invocation = AsyncMock(
            return_value=(
                MagicMock(),
                MagicMock(),
                "roots-platform-analytics",
                "RunSqlQuery",
            )
        )
        return service

    @staticmethod
    def _call():
        return (
            "roots-analytics.RunSqlQuery",
            {},
            SimpleNamespace(workspace_id=_WS),
            ToolCallMeta(
                execution_id="exec-1",
                workspace_id=_WS,
                tool_call_id=_ID,
                tool_name="roots-analytics.RunSqlQuery",
            ),
        )

    @staticmethod
    async def _stream(service):
        events = [
            e async for e in service.invoke_tool_stream(*TestBeforeDispatch._call())
        ]
        return events[-1]

    async def test_read_only_caller_is_refused_before_dispatch(
        self, catalogue, metadata_store, connector
    ):
        metadata_store.get_dataset.return_value = _existing()
        service = self._service(catalogue, connector, AsyncMock(return_value=False))

        response = await service.invoke_tool(*self._call())

        connector.invoke_tool.assert_not_awaited()
        assert response.is_error
        assert response.error_code == ErrorCode.PERMISSION_DENIED.value

    async def test_streaming_read_only_caller_is_refused_before_dispatch(
        self, catalogue, metadata_store, connector
    ):
        metadata_store.get_dataset.return_value = _existing()
        service = self._service(catalogue, connector, AsyncMock(return_value=False))

        response = await self._stream(service)

        connector.invoke_tool.assert_not_awaited()
        assert response.is_error
        assert response.error_code == ErrorCode.PERMISSION_DENIED.value

    async def test_writer_is_dispatched(self, catalogue, metadata_store, connector):
        metadata_store.get_dataset.return_value = _existing()
        service = self._service(catalogue, connector, AsyncMock(return_value=True))

        with pytest.raises(InvocationError):
            await self._stream(service)

        connector.invoke_tool.assert_awaited_once()

    async def test_new_id_is_dispatched_without_a_grant_lookup(
        self, catalogue, connector
    ):
        grant_check = AsyncMock(return_value=False)
        service = self._service(catalogue, connector, grant_check)

        with pytest.raises(InvocationError):
            await service.invoke_tool(*self._call())

        connector.invoke_tool.assert_awaited_once()
        grant_check.assert_not_awaited()


class TestWiring:
    """Without the check every overwrite is refused, so each hop must pass it on."""

    async def test_gateway_binds_the_caller_to_a_write_check(self, catalogue):
        grant_check = AsyncMock(return_value=True)
        gateway = GatewayService(
            registry=MagicMock(),
            connector=MagicMock(),
            datastore=catalogue,
            dataset_grant_check=grant_check,
        )
        context = SimpleNamespace(workspace_id=_WS)

        may_overwrite = gateway._invocation_service._may_overwrite(context)

        assert await may_overwrite(_ID)
        grant_check.assert_awaited_once_with(context, _ID, "write_output")

    def test_resources_wire_the_warden_grant_check(self):
        source = inspect.getsource(XylemResources._initialize_resources)

        assert (
            "dataset_grant_check=partial(check_dataset_grant, self._warden_client)"
            in source
        )

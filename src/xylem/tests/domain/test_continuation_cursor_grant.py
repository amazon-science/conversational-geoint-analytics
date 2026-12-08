"""A continuation cursor is authorized before the connector appends with it.

A connector query tool resumes from its ``cursor`` argument by appending to the
dataset the first call created, and it writes before ``register_output`` runs.
So the gateway refuses, without dispatching, a cursor that does not decode,
names another workspace, names a dataset that is not catalogued, or names one
the caller holds no write grant on. These drive ``invoke_tool`` and
``invoke_tool_stream`` with the connector mocked, so "dispatched" means the
connector was actually called.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models import IngestCursor, ToolInvocationResult
from fangorn.xylem.domain.services.invocation import InvocationService

_WS = "ws-1"
_DATASET = "tc-first"
_SENTINEL = ToolInvocationResult(content=[], is_error=False)


@pytest.fixture
def metadata_store():
    mock = AsyncMock()
    mock.get_dataset = AsyncMock(return_value=SimpleNamespace(id=_DATASET))
    return mock


@pytest.fixture
def grant_check():
    return AsyncMock(return_value=True)


@pytest.fixture
def service(metadata_store, grant_check):
    catalogue = MagicMock()
    catalogue.metadata = metadata_store
    catalogue.ensure_may_overwrite = AsyncMock()
    connector = MagicMock()
    connector.invoke_tool = AsyncMock(return_value=MagicMock())
    svc = InvocationService(
        registry_service=MagicMock(),
        connector=connector,
        catalogue=catalogue,
        resolver=None,
        dataset_grant_check=grant_check,
    )
    svc._resolve_tool_for_invocation = AsyncMock(
        return_value=(MagicMock(), MagicMock(), "roots-geospatial-ogc", "hazards")
    )
    svc._mark_server_healthy = AsyncMock()
    svc._finalize_invocation = AsyncMock(return_value=_SENTINEL)
    svc._create_progress_callback = MagicMock(return_value=None)
    yield svc


def _context(workspace_id: str = _WS) -> SimpleNamespace:
    return SimpleNamespace(workspace_id=workspace_id, readable_workspace_ids=None)


def _cursor(**overrides) -> str:
    fields = {
        "server": "roots-geospatial-ogc",
        "layer": "ns:hazards",
        "offset": 412,
        "workspace_id": _WS,
        "dataset_id": _DATASET,
        "snapshot_at": "2026-11-03T07:16:10Z",
    }
    return IngestCursor(**{**fields, **overrides}).encode()


async def _invoke(service, arguments, context=None):
    return await service.invoke_tool(
        "roots-geospatial-ogc__hazards", arguments, context or _context()
    )


class TestNoCursorIsANoOp:
    @pytest.mark.parametrize(
        "arguments",
        [
            {},
            {"ingest_cursor": None},
            {"ingest_cursor": ""},
            # Another tool's ordinary pagination cursor is not an ingest one.
            {"cursor": "page-2"},
        ],
    )
    async def test_dispatched_without_a_lookup(
        self, service, metadata_store, grant_check, arguments
    ):
        response = await _invoke(service, arguments)

        assert response is _SENTINEL
        service.connector.invoke_tool.assert_awaited_once()
        metadata_store.get_dataset.assert_not_awaited()
        grant_check.assert_not_awaited()


class TestARefusedCursorIsNeverDispatched:
    async def test_a_cursor_that_does_not_decode(self, service):
        response = await _invoke(service, {"ingest_cursor": "not-a-cursor"})

        assert response.is_error
        assert response.persisted is False
        assert response.error_code == ErrorCode.VALIDATION_ERROR.value
        service.connector.invoke_tool.assert_not_awaited()

    async def test_another_workspaces_cursor(self, service):
        response = await _invoke(
            service, {"ingest_cursor": _cursor(workspace_id="ws-secret")}
        )

        assert response.is_error
        assert response.error_code == ErrorCode.PERMISSION_DENIED.value
        assert "ws-secret" not in response.error_message
        service.connector.invoke_tool.assert_not_awaited()

    async def test_a_dataset_that_is_not_catalogued(self, service, metadata_store):
        metadata_store.get_dataset.return_value = None

        response = await _invoke(service, {"ingest_cursor": _cursor()})

        assert response.is_error
        assert response.error_code == ErrorCode.DATASET_NOT_FOUND.value
        metadata_store.get_dataset.assert_awaited_once_with(_WS, _DATASET)
        service.connector.invoke_tool.assert_not_awaited()

    async def test_no_write_grant_on_the_dataset(self, service, grant_check):
        grant_check.return_value = False
        context = _context()

        response = await _invoke(service, {"ingest_cursor": _cursor()}, context)

        assert response.is_error
        assert response.error_code == ErrorCode.PERMISSION_DENIED.value
        grant_check.assert_awaited_once_with(context, _DATASET, "write_output")
        service.connector.invoke_tool.assert_not_awaited()

    async def test_no_grant_check_wired_fails_closed(self, service):
        service.dataset_grant_check = None

        response = await _invoke(service, {"ingest_cursor": _cursor()})

        assert response.error_code == ErrorCode.PERMISSION_DENIED.value
        service.connector.invoke_tool.assert_not_awaited()


class TestAnAuthorizedCursorIsDispatched:
    async def test_dispatched_with_the_cursor_unchanged(self, service, grant_check):
        token = _cursor()

        response = await _invoke(service, {"ingest_cursor": token})

        assert response is _SENTINEL
        grant_check.assert_awaited_once()
        kwargs = service.connector.invoke_tool.await_args.kwargs
        assert kwargs["arguments"]["ingest_cursor"] == token


class TestTheStreamingPathIsGatedToo:
    async def _final(self, service, arguments):
        results = [
            event
            async for event in service.invoke_tool_stream(
                "roots-geospatial-ogc__hazards", arguments, _context()
            )
            if isinstance(event, ToolInvocationResult)
        ]
        return results[-1]

    async def test_refused_without_dispatch(self, service, grant_check):
        grant_check.return_value = False

        response = await self._final(service, {"ingest_cursor": _cursor()})

        assert response.is_error
        assert response.error_code == ErrorCode.PERMISSION_DENIED.value
        service.connector.invoke_tool.assert_not_awaited()

    async def test_authorized_is_dispatched(self, service):
        await self._final(service, {"ingest_cursor": _cursor()})

        service.connector.invoke_tool.assert_awaited_once()

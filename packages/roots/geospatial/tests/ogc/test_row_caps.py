"""The WFS tools' row cap is both bounded and handed to storage.

These are the two producers the truncation notice was built for, so they are the
two that must not be the ones that forget. Two facts are pinned:

* ``max_features`` is bounded *by the server's own cap*. Unbounded, it made
  ``ROOTS_OGC_MAX_OUTPUT`` a default rather than a cap, and an agent reading a
  truncation notice would raise it instead of narrowing the query.
* the effective cap bounds the fetch. A result that stops on it says so in its
  ``Ingest status`` line (``fangorn.roots.geospatial.ogc.ingest``) rather than a storage notice.

The schema is read off the registered tool rather than matched in source text,
so an inverted bound fails here instead of passing a substring check.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.server.fastmcp import FastMCP

from fangorn.roots.geospatial.ogc.models.discovery import LayerInfo, ServiceMetadata
from fangorn.roots.geospatial.ogc.models.types import WFSVersion
from fangorn.roots.geospatial.ogc.services.tool_manager import ToolRegistrationManager

CAP = 250

_LAYER = LayerInfo(typename="ns:hazards", title="Hazards")


def _service_metadata() -> ServiceMetadata:
    return ServiceMetadata(
        url="https://example.test/wfs",
        version=WFSVersion.VERSION_2_0_0,
        title="Test WFS",
        layers=[_LAYER],
        capabilities=["GetFeature"],
        supports_paging=True,
    )


def _register(mode: str) -> dict[str, object]:
    """Register the WFS tools against a fake app, returning them by name."""
    registered: dict[str, object] = {}

    def _decorator(*, name: str, **_kwargs):
        def _wrap(fn):
            registered[name] = fn
            return fn

        return _wrap

    app = MagicMock()
    app.tool.side_effect = _decorator

    manager = ToolRegistrationManager(max_output=CAP)
    manager.register_tools(
        app=app,
        service_metadata=_service_metadata(),
        query_service=MagicMock(),
        storage=MagicMock(),
        mode=mode,
    )
    return registered


def _max_features_schema(fn) -> dict:
    mcp = FastMCP("schema-probe")
    mcp.add_tool(fn, name="probe")
    return mcp._tool_manager.get_tool("probe").parameters["properties"]["max_features"]


@pytest.mark.parametrize(
    "mode, tool_name",
    [("per-layer", "hazards"), ("search", "GetFeatures")],
)
class TestTheCapIsAdvertisedAndEnforced:
    def test_the_schema_bounds_max_features_by_the_server_cap(self, mode, tool_name):
        tools = _register(mode)
        assert tool_name in tools, sorted(tools)

        schema = _max_features_schema(tools[tool_name])

        assert schema["default"] == CAP
        assert schema["maximum"] == CAP
        assert schema["minimum"] == 1

    def test_the_description_offers_narrowing_not_raising(self, mode, tool_name):
        """With the cap as the ceiling there is nothing to raise, so the text
        the agent reads must not suggest it: it offers the cursor and
        narrowing instead."""
        schema = _max_features_schema(_register(mode)[tool_name])

        assert "cursor" in schema["description"]
        assert "Narrow the query" in schema["description"]
        assert "costs time" not in schema["description"]


def _query_service() -> MagicMock:
    service = MagicMock()
    service.count_matches = AsyncMock(return_value=None)
    service.resolve_sort_property = AsyncMock(return_value=None)
    return service


def _register_with(mode: str, service: MagicMock) -> dict[str, object]:
    registered: dict[str, object] = {}

    def _decorator(*, name: str, **_kwargs):
        def _wrap(fn):
            registered[name] = fn
            return fn

        return _wrap

    app = MagicMock()
    app.tool.side_effect = _decorator
    storage = MagicMock(supports_continuation=False, source_name="roots-geospatial-ogc")
    ToolRegistrationManager(max_output=CAP).register_tools(
        app=app,
        service_metadata=_service_metadata(),
        query_service=service,
        storage=storage,
        mode=mode,
    )
    return registered


@pytest.mark.parametrize(
    "mode, tool_name, extra",
    [
        ("per-layer", "hazards", {}),
        ("search", "GetFeatures", {"typename": "ns:hazards"}),
    ],
)
class TestTheCapBoundsTheFetch:
    """The cap bounds what the pager fetches; the status block, not a storage
    notice, reports a result that stopped on it."""

    @pytest.mark.asyncio
    async def test_the_tool_fetches_at_most_its_cap(self, mode, tool_name, extra):
        service = _query_service()
        tool = _register_with(mode, service)[tool_name]

        with (
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.stream_pages_to_storage",
                AsyncMock(return_value=[MagicMock(text="preview")]),
            ) as stream,
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.require_request_context",
                MagicMock(),
            ),
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.read_client_ctx",
                MagicMock(return_value={"tool_call": {"tool_call_id": "tc-1"}}),
            ),
        ):
            # Passed explicitly: calling the undecorated function leaves
            # pydantic Field defaults as FieldInfo objects.
            await tool(
                MagicMock(),
                **extra,
                location=None,
                filter_expression=None,
                max_features=7,
                ingest_cursor=None,
            )

        assert service.retrieve_pages.call_args.kwargs["max_features"] == 7
        assert stream.await_args.kwargs["row_cap"] is None

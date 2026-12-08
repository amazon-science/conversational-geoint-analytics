"""Tests for Location tool handler error mapping.

Every Location tool reports SERVICE_UNAVAILABLE when the Location client failed
to initialise, and maps AWS throttling and access-denied errors to
RATE_LIMITED / CAPABILITY_UNAVAILABLE rather than INVOCATION_ERROR.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger

os.environ.setdefault("ROOTS_LOCATION_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_LOCATION_WARDEN_URL", "http://warden:8010")

from fangorn.heartwood.mcp import WorkerContext  # noqa: E402
from fangorn.heartwood.utils.context import RequestContext  # noqa: E402
from fangorn.roots.geospatial.location.app import app  # noqa: E402
from fangorn.roots.geospatial.location.tools.calculate_route import calculate_route_tool  # noqa: E402
from fangorn.roots.geospatial.location.tools.geocode import geocode_tool  # noqa: E402
from fangorn.roots.geospatial.location.tools.optimize_waypoints import (  # noqa: E402
    optimize_waypoints_tool,
)
from fangorn.roots.geospatial.location.tools.reverse_geocode import reverse_geocode_tool  # noqa: E402
from fangorn.roots.geospatial.location.tools.search_nearby import search_nearby_tool  # noqa: E402
from fangorn.roots.geospatial.location.tools.search_places import search_places_tool  # noqa: E402

_ROUTE = {
    "origin_longitude": -77.0,
    "origin_latitude": 38.9,
    "destination_longitude": -77.1,
    "destination_latitude": 38.8,
    "output_title": "t",
    "travel_mode": "Car",
}

# (tool, client method it calls, kwargs)
_TOOLS: list[tuple[Callable[..., Awaitable[list]], str, dict]] = [
    (calculate_route_tool, "calculate_route", {**_ROUTE, "waypoints": None}),
    (
        optimize_waypoints_tool,
        "optimize_waypoints",
        {**_ROUTE, "waypoints": [[-77.05, 38.85], [-77.02, 38.87]]},
    ),
    (
        search_nearby_tool,
        "search_nearby",
        {
            "longitude": -77.0,
            "latitude": 38.9,
            "radius_meters": 1000,
            "output_title": "t",
            "max_results": 5,
        },
    ),
    (
        search_places_tool,
        "search_text",
        {
            "query_text": "coffee",
            "output_title": "t",
            "bias_position": [-77.0, 38.9],
            "filter_bounding_box": None,
            "max_results": 5,
        },
    ),
    (
        geocode_tool,
        "geocode",
        {
            "query_text": "x",
            "output_title": "t",
            "bias_position": None,
            "max_results": 5,
        },
    ),
    (
        reverse_geocode_tool,
        "reverse_geocode",
        {"longitude": -77.0, "latitude": 38.9, "output_title": "t", "max_results": 5},
    ),
]
_IDS = [method for _, method, _ in _TOOLS]


@pytest.fixture
def warnings():
    """Every WARNING logged during the test, as its message."""
    messages: list[str] = []
    sink_id = logger.add(
        lambda m: messages.append(m.record["message"]), level="WARNING"
    )
    yield messages
    logger.remove(sink_id)


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "boom"}}, "Op")


def _patch_ctx():
    worker = WorkerContext(
        workspace_id="ws-test-abc",
        tool_call_id="tc-test",
        execution_id="exec-000",
        request_context=RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-test-abc",
            scopes=["read", "write", "execute"],
            auth_token="test-jwt-token",
            execution_id="exec-000",
        ),
    )
    return patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker)


async def _call(tool: Callable[..., Awaitable[list]], kwargs: dict) -> McpError:
    with _patch_ctx(), pytest.raises(McpError) as exc:
        await tool(ctx=MagicMock(), **kwargs)
    return exc.value


class TestLocationClientUnavailable:
    @pytest.mark.parametrize(("tool", "method", "kwargs"), _TOOLS, ids=_IDS)
    @pytest.mark.asyncio
    async def test_missing_client_is_service_unavailable(self, tool, method, kwargs):
        app.state.location_client = None
        app.state.storage = MagicMock()

        err = await _call(tool, kwargs)

        assert err.error.data["error_code"] == ErrorCode.SERVICE_UNAVAILABLE
        assert "NoneType" not in err.error.message


class TestLocationAwsErrorMapping:
    @pytest.mark.parametrize(("tool", "method", "kwargs"), _TOOLS, ids=_IDS)
    @pytest.mark.parametrize(
        ("aws_code", "expected"),
        [
            ("ThrottlingException", ErrorCode.RATE_LIMITED),
            ("AccessDeniedException", ErrorCode.CAPABILITY_UNAVAILABLE),
            ("ResourceNotFoundException", ErrorCode.CAPABILITY_UNAVAILABLE),
            ("ValidationException", ErrorCode.QUERY_ERROR),
            ("InternalServerException", ErrorCode.INVOCATION_ERROR),
        ],
    )
    @pytest.mark.asyncio
    async def test_aws_error_code_maps(self, tool, method, kwargs, aws_code, expected):
        client = MagicMock()
        setattr(client, method, AsyncMock(side_effect=_client_error(aws_code)))
        app.state.location_client = client
        app.state.storage = MagicMock()

        err = await _call(tool, kwargs)

        assert err.error.data["error_code"] == expected

    @pytest.mark.parametrize(("tool", "method", "kwargs"), _TOOLS, ids=_IDS)
    @pytest.mark.asyncio
    async def test_aws_error_is_logged(self, tool, method, kwargs, warnings):
        client = MagicMock()
        setattr(
            client, method, AsyncMock(side_effect=_client_error("ThrottlingException"))
        )
        app.state.location_client = client
        app.state.storage = MagicMock()

        await _call(tool, kwargs)

        assert any("ThrottlingException" in m for m in warnings)

    @pytest.mark.parametrize(("tool", "method", "kwargs"), _TOOLS, ids=_IDS)
    @pytest.mark.asyncio
    async def test_non_aws_error_is_invocation_error(self, tool, method, kwargs):
        client = MagicMock()
        setattr(client, method, AsyncMock(side_effect=RuntimeError("bad")))
        app.state.location_client = client
        app.state.storage = MagicMock()

        err = await _call(tool, kwargs)

        assert err.error.data["error_code"] == ErrorCode.INVOCATION_ERROR

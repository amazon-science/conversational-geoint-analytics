"""Tests for heartwood gateway models."""

import json

import pydantic
import pytest

from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ServerToolGroup,
    ToolContent,
    ToolContentType,
    ToolInvocationResult,
    ToolSearchResult,
    TransportType,
)
from fangorn.heartwood.models.tool import ToolDefinition

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def server_registration():
    """Provide a server registration."""
    return ServerRegistration(
        id="roots-geospatial-esri",
        name="Roots ESRI",
        endpoint="http://localhost:8001/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )


@pytest.fixture
def tool_definition():
    """Provide a tool definition."""
    return ToolDefinition(
        name="GetFeatures",
        server_id="roots-geospatial-esri",
        description="Get features from ESRI service",
        input_schema={"type": "object", "properties": {"layer": {"type": "string"}}},
    )


# ============================================================================
# TransportType Tests
# ============================================================================


class TestTransportType:
    def test_stdio_value(self):
        assert TransportType.STDIO == "stdio"

    def test_sse_value(self):
        assert TransportType.SSE == "sse"

    def test_streamable_http_value(self):
        assert TransportType.STREAMABLE_HTTP == "streamable-http"


# ============================================================================
# HealthStatus Tests
# ============================================================================


class TestHealthStatus:
    def test_healthy_value(self):
        assert HealthStatus.HEALTHY == "healthy"

    def test_degraded_value(self):
        assert HealthStatus.DEGRADED == "degraded"

    def test_unreachable_value(self):
        assert HealthStatus.UNREACHABLE == "unreachable"

    def test_unknown_value(self):
        assert HealthStatus.UNKNOWN == "unknown"


# ============================================================================
# ServerRegistration Tests
# ============================================================================


class TestServerRegistration:
    def test_basic_creation(self, server_registration):
        assert server_registration.id == "roots-geospatial-esri"
        assert server_registration.name == "Roots ESRI"
        assert server_registration.transport == TransportType.STREAMABLE_HTTP

    def test_default_health_status(self, server_registration):
        assert server_registration.health_status == HealthStatus.UNKNOWN

    def test_default_heartbeat_enabled(self, server_registration):
        assert server_registration.heartbeat_enabled is True

    def test_default_heartbeat_interval(self, server_registration):
        assert server_registration.heartbeat_interval_seconds == 60

    def test_default_consecutive_failures(self, server_registration):
        assert server_registration.consecutive_failures == 0

    def test_optional_tool_group(self, server_registration):
        assert server_registration.tool_group is None

    def test_with_tool_group(self):
        reg = ServerRegistration(
            id="roots-geospatial-esri",
            name="Roots ESRI",
            endpoint="http://localhost:8001/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            tool_group=ServerToolGroup.DATA_LAYERS,
        )
        assert reg.tool_group == ServerToolGroup.DATA_LAYERS
        assert reg.tool_group == "data-layers"

    def test_tool_group_coerced_from_string(self):
        """A registration built from a raw wire string (DB/JSON) coerces to the
        enum — so ``== "data-layers"`` comparisons across the codebase hold."""
        reg = ServerRegistration(
            id="roots-geospatial-esri",
            name="Roots ESRI",
            endpoint="http://localhost:8001/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            tool_group="capabilities",
        )
        assert reg.tool_group is ServerToolGroup.CAPABILITIES

    def test_unknown_tool_group_rejected(self):
        """An unknown group is a typo, not a silent bare string — the whole
        point of the typed field is to reject it at the registration boundary."""
        with pytest.raises(pydantic.ValidationError):
            ServerRegistration(
                id="roots-geospatial-esri",
                name="Roots ESRI",
                endpoint="http://localhost:8001/mcp",
                transport=TransportType.STREAMABLE_HTTP,
                tool_group="not-a-real-group",
            )


# ============================================================================
# ServerToolGroup Tests
# ============================================================================


class TestServerToolGroup:
    def test_data_layers_value(self):
        assert ServerToolGroup.DATA_LAYERS == "data-layers"

    def test_capabilities_value(self):
        assert ServerToolGroup.CAPABILITIES == "capabilities"

    def test_is_str_subclass(self):
        """StrEnum members are plain strings on the wire / in SQL binds."""
        assert isinstance(ServerToolGroup.DATA_LAYERS, str)


# ============================================================================
# ToolContent Tests
# ============================================================================


class TestToolContent:
    def test_from_text(self):
        content = ToolContent.from_text("hello")
        assert content.type == ToolContentType.TEXT
        assert content.text == "hello"

    def test_from_mcp_content_text(self):
        content = ToolContent.from_mcp_content({"type": "text", "text": "test"})
        assert content.type == ToolContentType.TEXT
        assert content.text == "test"

    def test_from_mcp_content_image(self):
        content = ToolContent.from_mcp_content({
            "type": "image",
            "mimeType": "image/png",
            "data": "base64data",
        })
        assert content.type == ToolContentType.IMAGE
        assert content.mime_type == "image/png"
        assert content.data == "base64data"

    def test_from_mcp_content_resource(self):
        content = ToolContent.from_mcp_content({
            "type": "resource",
            "resource": {
                "uri": "s3://bucket/key",
                "mimeType": "application/json",
                "text": "resource text",
            },
        })
        assert content.type == ToolContentType.RESOURCE
        assert content.uri == "s3://bucket/key"
        assert content.mime_type == "application/json"
        assert content.text == "resource text"

    def test_from_mcp_content_unknown_type_falls_back_to_text(self):
        content = ToolContent.from_mcp_content({"type": "unknown", "foo": "bar"})
        assert content.type == ToolContentType.TEXT

    def test_get_text_for_text_content(self):
        content = ToolContent.from_text("hello")
        assert content.get_text() == "hello"

    def test_get_text_for_image_content(self):
        content = ToolContent(type=ToolContentType.IMAGE, mime_type="image/png")
        assert content.get_text() == "[Image: image/png]"

    def test_get_text_for_resource_content_with_text(self):
        content = ToolContent(
            type=ToolContentType.RESOURCE,
            text="resource text",
            uri="s3://bucket/key",
        )
        assert content.get_text() == "resource text"

    def test_get_text_for_resource_content_without_text(self):
        content = ToolContent(
            type=ToolContentType.RESOURCE,
            uri="s3://bucket/key",
        )
        assert content.get_text() == "[Resource: s3://bucket/key]"

    def test_get_text_for_empty_text_content(self):
        content = ToolContent(type=ToolContentType.TEXT)
        assert content.get_text() == ""


# ============================================================================
# ToolInvocationResult Tests
# ============================================================================


class TestToolInvocationResult:
    def test_default_values(self):
        result = ToolInvocationResult()
        assert result.content == []
        assert result.is_error is False
        assert result.error_message is None
        assert result.error_code is None
        assert result.persisted is False

    def test_get_error_text_with_error_message(self):
        result = ToolInvocationResult(
            is_error=True,
            error_message="Something failed",
        )
        assert result.get_error_text() == "Something failed"

    def test_get_error_text_from_content(self):
        result = ToolInvocationResult(
            is_error=True,
            content=[ToolContent.from_text("Error details")],
        )
        assert result.get_error_text() == "Error details"

    def test_get_error_text_unknown(self):
        result = ToolInvocationResult(is_error=True)
        assert result.get_error_text() == "Unknown error"

    def test_get_text_content(self):
        result = ToolInvocationResult(
            content=[
                ToolContent.from_text("line 1"),
                ToolContent.from_text("line 2"),
            ]
        )
        assert result.get_text_content() == "line 1\nline 2"

    def test_to_serializable_with_artifact(self):
        artifact = {"id": "ds-123", "location": "s3://bucket/ds.parquet", "size": 100}
        result = ToolInvocationResult(artifact=artifact)
        assert result.to_serializable() == artifact

    def test_to_serializable_with_json_content(self):
        json_str = json.dumps({"key": "value"})
        result = ToolInvocationResult(content=[ToolContent.from_text(json_str)])
        assert result.to_serializable() == {"key": "value"}

    def test_to_serializable_with_plain_text(self):
        result = ToolInvocationResult(content=[ToolContent.from_text("plain text")])
        assert result.to_serializable() == "plain text"

    def test_to_serializable_with_multiple_items(self):
        result = ToolInvocationResult(
            content=[
                ToolContent.from_text("item 1"),
                ToolContent.from_text("item 2"),
            ]
        )
        assert result.to_serializable() == {"items": ["item 1", "item 2"]}

    def test_to_serializable_empty(self):
        result = ToolInvocationResult()
        assert result.to_serializable() is None

    def test_to_serializable_keeps_a_bare_list_bare(self):
        """A tool whose only block is a JSON array serializes to that array.

        Consumers key off the shape: the sandbox thrash guard exempts a repeat
        that returned ``[]``, and the tool-return event reports a list's length.
        Rewrapping it as ``{"items": [...]}`` would change both for every tool that
        returns a bare list, including ``list_capabilities``.
        """
        result = ToolInvocationResult(
            content=[ToolContent.from_text(json.dumps([{"a": 1}, {"a": 2}]))]
        )
        assert result.to_serializable() == [{"a": 1}, {"a": 2}]

        empty = ToolInvocationResult(content=[ToolContent.from_text("[]")])
        assert empty.to_serializable() == []


class TestToolInvocationResultInlineRows:
    """``to_serializable()`` is the single point the sandbox SDK reads rows from."""

    _ROWS = [{"day": "2024-01-01", "n": 53}]

    def test_rows_merge_onto_the_artifact_without_mutating_it(self):
        """The artifact is the projection the catalogue record was written from."""
        artifact = {"id": "ds-1", "size": 1}
        result = ToolInvocationResult(artifact=artifact, data=self._ROWS)

        assert result.to_serializable() == {"id": "ds-1", "size": 1, "data": self._ROWS}
        assert "data" not in artifact
        assert "data" not in result.artifact

    def test_rows_survive_a_failed_catalogue_write(self):
        """No artifact (persistence failed) must not cost the rows."""
        result = ToolInvocationResult(
            content=[ToolContent.from_text(json.dumps({"id": "ds-1"}))],
            data=self._ROWS,
        )

        assert result.to_serializable() == {"id": "ds-1", "data": self._ROWS}

    def test_rows_with_no_content_still_reach_the_sdk(self):
        result = ToolInvocationResult(data=self._ROWS)

        assert result.to_serializable() == {"data": self._ROWS}

    def test_an_empty_row_list_survives_as_an_empty_list(self):
        """A query that legitimately returned zero rows is not "no rows"."""
        result = ToolInvocationResult(artifact={"id": "ds-0"}, data=[])

        assert result.to_serializable() == {"id": "ds-0", "data": []}

    def test_rows_are_never_dropped_for_a_non_dict_payload(self):
        """Not reachable from a real producer, but silence would be the worst
        failure — the rows are wrapped rather than discarded."""
        result = ToolInvocationResult(
            content=[ToolContent.from_text(json.dumps([1, 2]))], data=self._ROWS
        )

        assert result.to_serializable() == {"items": [1, 2], "data": self._ROWS}

    def test_no_rows_means_no_data_key(self):
        result = ToolInvocationResult(artifact={"id": "ds-1"})

        assert result.to_serializable() == {"id": "ds-1"}


# ============================================================================
# ToolSearchResult Tests
# ============================================================================


class TestToolSearchResult:
    def test_creation(self, tool_definition, server_registration):
        result = ToolSearchResult(
            tool=tool_definition,
            server=server_registration,
            relevance_score=0.95,
        )
        assert result.relevance_score == 0.95
        assert result.tool.name == "GetFeatures"
        assert result.server.id == "roots-geospatial-esri"

    def test_default_relevance_score(self, tool_definition, server_registration):
        result = ToolSearchResult(
            tool=tool_definition,
            server=server_registration,
        )
        assert result.relevance_score == 1.0

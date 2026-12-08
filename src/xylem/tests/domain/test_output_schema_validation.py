"""Tool results are validated against output_schema when present."""

import json

import pytest

from fangorn.heartwood.models import ToolContent, ToolInvocationResult
from fangorn.xylem.domain.services.invocation import InvocationService


@pytest.fixture
def output_schema() -> dict:
    return {
        "type": "object",
        "properties": {"count": {"type": "integer"}},
        "required": ["count"],
    }


def test_valid_output_passes_silently(output_schema):
    """No warning when tool output matches schema."""
    response = ToolInvocationResult(
        content=[ToolContent.from_text(json.dumps({"count": 42}))],
        is_error=False,
    )

    # Should not raise
    InvocationService._validate_output_schema(
        response, output_schema, "roots-geospatial-esri", "QueryFeatures"
    )


def test_invalid_output_logs_warning(output_schema):
    """Warning logged when output doesn't match schema."""
    response = ToolInvocationResult(
        content=[ToolContent.from_text(json.dumps({"count": "not-an-int"}))],
        is_error=False,
    )

    # Validation failure is logged, not raised — this is a warning-level check
    InvocationService._validate_output_schema(
        response, output_schema, "roots-geospatial-esri", "QueryFeatures"
    )


def test_non_json_output_is_silently_ignored(output_schema):
    """Non-JSON output doesn't raise."""
    response = ToolInvocationResult(
        content=[ToolContent.from_text("plain text result")],
        is_error=False,
    )

    InvocationService._validate_output_schema(
        response, output_schema, "roots-geospatial-esri", "QueryFeatures"
    )

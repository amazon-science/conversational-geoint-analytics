"""Test data fixtures for integration tests.

This module provides sample data for testing:
- unique_id: UUID-based unique identifiers
- sample_geojson: GeoJSON FeatureCollection
- sample_tabular_data: Tabular data rows
- sample_agent_data: Agent definition data
"""

import uuid

import pytest


@pytest.fixture
def unique_id() -> str:
    """Generate a unique ID for test isolation."""
    return uuid.uuid4().hex[:12]


@pytest.fixture
def sample_geojson() -> dict:
    """Create a valid GeoJSON FeatureCollection for testing."""
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-122.4, 37.8]},
                "properties": {"id": 1, "name": "Test Point"},
            }
        ],
    }


@pytest.fixture
def sample_tabular_data() -> list[dict]:
    """Create sample tabular data for testing."""
    return [
        {"id": 1, "name": "Alice", "city": "New York", "score": 85},
        {"id": 2, "name": "Bob", "city": "San Francisco", "score": 92},
        {"id": 3, "name": "Charlie", "city": "Chicago", "score": 78},
    ]


@pytest.fixture
def sample_agent_data(unique_id: str) -> dict:
    """Create sample agent definition data for testing.

    This fixture provides a complete agent definition with all required fields.
    Used across Entmoot agent CRUD, authorization, and invocation tests.
    """
    return {
        "id": f"test-agent-{unique_id}",
        "name": f"Test Agent {unique_id}",
        "description": "Integration test agent",
        "system_prompt": "You are a helpful test agent.",
        "tool_groups": [
            {
                "name": "xylem-workspace",
                "description": "Gateway discovery and metadata tools",
                "tools": [],
            }
        ],
        "model_id": "us.anthropic.claude-sonnet-4-6",
        "max_iterations": 5,
        "metadata": {"test": True},
    }

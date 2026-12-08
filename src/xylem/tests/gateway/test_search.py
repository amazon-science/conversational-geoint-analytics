"""Tests for tool search implementations."""

import pytest

from fangorn.heartwood.models import ToolDefinition
from fangorn.xylem.gateway.search import (
    AllToolsSearcher,
    PatternMatchSearcher,
    create_searcher,
)


@pytest.fixture
def sample_tools() -> list[ToolDefinition]:
    """Create sample tools for testing."""
    return [
        ToolDefinition(
            name="QueryFeatureService",
            server_id="roots-geospatial-esri",
            description="Query features from an ArcGIS Feature Service",
            capabilities=["geospatial-query", "feature-service"],
        ),
        ToolDefinition(
            name="RunSQL",
            server_id="xylem-workspace",
            description="Execute SQL queries against datasets",
            capabilities=["analytics", "sql"],
        ),
        ToolDefinition(
            name="CorrelateDatasets",
            server_id="xylem-workspace",
            description="Correlate multiple datasets spatially and temporally",
            capabilities=["analytics", "correlation"],
        ),
        ToolDefinition(
            name="GetWeatherData",
            server_id="weather-mcp",
            description="Fetch weather data for a location",
            capabilities=["external-api", "weather"],
        ),
    ]


class TestAllToolsSearcher:
    """Tests for AllToolsSearcher."""

    def test_returns_all_tools(self, sample_tools: list[ToolDefinition]):
        """Test that all tools are returned without filtering."""
        searcher = AllToolsSearcher()

        results = searcher.search(sample_tools)

        assert len(results) == 4

    def test_respects_limit(self, sample_tools: list[ToolDefinition]):
        """Test that limit is respected."""
        searcher = AllToolsSearcher()

        results = searcher.search(sample_tools, limit=2)

        assert len(results) == 2

    def test_filters_by_capabilities(self, sample_tools: list[ToolDefinition]):
        """Test filtering by capability tags."""
        searcher = AllToolsSearcher()

        results = searcher.search(sample_tools, capabilities=["analytics"])

        assert len(results) == 2
        assert all("analytics" in t.capabilities for t in results)


class TestPatternMatchSearcher:
    """Tests for PatternMatchSearcher."""

    def test_regex_search_name(self, sample_tools: list[ToolDefinition]):
        """Test regex matching against tool name."""
        searcher = PatternMatchSearcher()

        results = searcher.search(sample_tools, query="Feature")

        # Matches QueryFeatureService (name and description contain "Feature")
        assert len(results) == 1
        assert results[0].name == "QueryFeatureService"

    def test_regex_search_description(self, sample_tools: list[ToolDefinition]):
        """Test regex matching against description."""
        searcher = PatternMatchSearcher()

        results = searcher.search(sample_tools, query="weather")

        assert len(results) == 1
        assert results[0].name == "GetWeatherData"

    def test_case_insensitive_by_default(self, sample_tools: list[ToolDefinition]):
        """Test that search is case-insensitive by default."""
        searcher = PatternMatchSearcher()

        results = searcher.search(sample_tools, query="FEATURE")

        # Matches QueryFeatureService regardless of case
        assert len(results) == 1
        assert results[0].name == "QueryFeatureService"

    def test_case_sensitive_option(self, sample_tools: list[ToolDefinition]):
        """Test case-sensitive search option."""
        searcher = PatternMatchSearcher(case_sensitive=True)

        results = searcher.search(sample_tools, query="QUERY")

        assert len(results) == 0

    def test_no_query_returns_all(self, sample_tools: list[ToolDefinition]):
        """Test that no query returns all tools."""
        searcher = PatternMatchSearcher()

        results = searcher.search(sample_tools, query=None)

        assert len(results) == 4

    def test_filters_by_capabilities(self, sample_tools: list[ToolDefinition]):
        """Test combining query with capability filter."""
        searcher = PatternMatchSearcher()

        # Search for "SQL" with analytics capability
        results = searcher.search(sample_tools, query="SQL", capabilities=["analytics"])

        assert len(results) == 1
        assert results[0].name == "RunSQL"


class TestCreateSearcher:
    """Tests for create_searcher factory function."""

    def test_creates_pattern_searcher_by_default(self):
        """Test that pattern searcher is created by default."""
        searcher = create_searcher()

        assert isinstance(searcher, PatternMatchSearcher)

    def test_creates_all_tools_searcher(self):
        """Test creating all tools searcher."""
        searcher = create_searcher("all")

        assert isinstance(searcher, AllToolsSearcher)

    def test_creates_pattern_searcher_explicit(self):
        """Test creating pattern searcher explicitly."""
        searcher = create_searcher("pattern")

        assert isinstance(searcher, PatternMatchSearcher)

    def test_invalid_type_raises_error(self):
        """Test that invalid search type raises ValueError."""
        with pytest.raises(ValueError, match="Unknown search_type"):
            create_searcher("invalid")

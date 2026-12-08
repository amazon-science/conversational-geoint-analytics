"""Canary tests for external MCP server integrations.

These tests validate that external MCP servers (ESRI, OGC, Roots) are healthy
and responding. Designed for frequent execution in production monitoring.

Roots servers have no gateway route of their own, so each check goes
the way an agent does: its ``require_*`` gate has Xylem probe the server, and
the test lists the server's tools through Xylem's passthrough gateway MCP.

Run with:
    uv run pytest packages/tests/integration/canary/test_integrations.py -v -m canary
"""

import pytest
from conftest import MCP_TIMEOUT_STANDARD, create_mcp_session

pytestmark = [pytest.mark.asyncio, pytest.mark.canary]


async def _assert_serves_tools(address: str, auth_headers: dict[str, str]) -> None:
    """The server's tools are callable through Xylem's passthrough gateway MCP."""
    async with create_mcp_session(
        address, auth_headers, MCP_TIMEOUT_STANDARD
    ) as session:
        tools = (await session.list_tools()).tools
    assert tools, f"{address} lists no tools through Xylem's gateway MCP"


class TestEsriServersHealth:
    """Canary tests for ESRI MCP servers."""

    async def test_esri_server_1_responds(
        self,
        require_roots_geospatial_esri_1: None,
        auth_headers: dict[str, str],
        esri_server_1_url: str,
    ) -> None:
        """ESRI Server 1 serves its tools through Xylem."""
        await _assert_serves_tools(esri_server_1_url, auth_headers)

    async def test_esri_server_2_responds(
        self,
        require_roots_geospatial_esri_2: None,
        auth_headers: dict[str, str],
        esri_server_2_url: str,
    ) -> None:
        """ESRI Server 2 serves its tools through Xylem."""
        await _assert_serves_tools(esri_server_2_url, auth_headers)


class TestOgcServersHealth:
    """Canary tests for OGC MCP servers."""

    async def test_ogc_usgs_responds(
        self,
        require_ogc_usgs: None,
        auth_headers: dict[str, str],
        ogc_usgs_url: str,
    ) -> None:
        """OGC USGS server serves its tools through Xylem."""
        await _assert_serves_tools(ogc_usgs_url, auth_headers)

    async def test_ogc_noaa_responds(
        self,
        require_ogc_noaa: None,
        auth_headers: dict[str, str],
        ogc_noaa_url: str,
    ) -> None:
        """OGC NOAA server serves its tools through Xylem."""
        await _assert_serves_tools(ogc_noaa_url, auth_headers)


class TestRootsGeospatialHealth:
    """Canary tests for Roots Geospatial MCP server."""

    async def test_roots_geospatial_responds(
        self,
        require_roots_geospatial_geoprocessing: None,
        auth_headers: dict[str, str],
        roots_geospatial_url: str,
    ) -> None:
        """Roots Geospatial serves its tools through Xylem."""
        await _assert_serves_tools(roots_geospatial_url, auth_headers)


class TestRootsLocationHealth:
    """Canary tests for Roots Location MCP server."""

    async def test_roots_location_responds(
        self,
        require_roots_geospatial_location: None,
        auth_headers: dict[str, str],
        roots_location_url: str,
    ) -> None:
        """Roots Location serves its tools through Xylem."""
        await _assert_serves_tools(roots_location_url, auth_headers)


class TestRootsTextAnalysisHealth:
    """Canary tests for Roots Text Analysis MCP server."""

    async def test_roots_text_analysis_responds(
        self,
        require_roots_text_documents: None,
        auth_headers: dict[str, str],
        roots_text_analysis_url: str,
    ) -> None:
        """Roots Text Analysis serves its tools through Xylem."""
        await _assert_serves_tools(roots_text_analysis_url, auth_headers)


class TestRootsStacHealth:
    """Canary tests for Roots STAC catalog MCP server."""

    async def test_roots_stac_responds(
        self,
        require_roots_geospatial_stac: None,
        auth_headers: dict[str, str],
        roots_stac_url: str,
    ) -> None:
        """Roots STAC serves its tools through Xylem."""
        await _assert_serves_tools(roots_stac_url, auth_headers)


class TestRootsOpenapiHealth:
    """Canary tests for the generic Roots OpenAPI MCP server."""

    async def test_roots_openapi_responds(
        self,
        require_roots_connectors_openapi: None,
        auth_headers: dict[str, str],
        roots_openapi_url: str,
    ) -> None:
        """Roots OpenAPI serves its tools through Xylem."""
        await _assert_serves_tools(roots_openapi_url, auth_headers)

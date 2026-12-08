"""Tests for the OGC MCP server lifespan.

Discovery is a launch-critical dependency: the lifespan must FAIL STARTUP by
propagating ``WFSDiscoveryError`` rather than swallowing it and yielding a
running app with no tools. This guards against reintroducing the old
swallow-and-serve-empty ``try/except`` — the bug that left a bricked-but-"Ready"
replica in the Service's rotation.
"""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def _ogc_env(monkeypatch):
    """Provide the required config env vars so ``fangorn.roots.geospatial.ogc.app`` can import.

    The module builds ``OGCMCPServerConfig()`` at import time, which requires
    ``wfs_url``, ``s3_bucket``, and ``warden_url``.
    """
    monkeypatch.setenv("ROOTS_OGC_WFS_URL", "http://wfs.test/ows")
    monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
    monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://warden.test")


class TestLifespanFailsStartupOnDiscoveryFailure:
    """The lifespan propagates discovery failure instead of serving empty."""

    def test_lifespan_propagates_discovery_error(self):
        from fangorn.roots.geospatial.ogc.app import app, lifespan
        from fangorn.roots.geospatial.ogc.models.exceptions import WFSDiscoveryError

        with (
            patch("fangorn.roots.geospatial.ogc.app.StorageFactory"),
            patch("fangorn.roots.geospatial.ogc.app.shutdown_tracing"),
            patch("fangorn.roots.geospatial.ogc.app.OGCHTTPClient") as http_cls,
            patch(
                "fangorn.roots.geospatial.ogc.app.WFSServiceDiscoveryEngine"
            ) as engine_cls,
        ):
            # OGCHTTPClient is entered as an async context manager on the exit
            # stack; ensure its __aexit__ returns falsy so it does NOT suppress
            # the propagating exception during unwind.
            http = http_cls.return_value
            http.__aenter__.return_value = http
            http.__aexit__.return_value = False

            engine = engine_cls.return_value
            engine.discover_and_analyze_with_retry = AsyncMock(
                side_effect=WFSDiscoveryError("discovery failed after 3 attempts")
            )

            async def run() -> None:
                async with lifespan(app):
                    # Startup must raise before yielding a running app.
                    raise AssertionError("lifespan yielded despite discovery failure")

            with pytest.raises(WFSDiscoveryError):
                asyncio.run(run())

            # Discovery was attempted via the retry wrapper, not swallowed.
            engine.discover_and_analyze_with_retry.assert_awaited_once()

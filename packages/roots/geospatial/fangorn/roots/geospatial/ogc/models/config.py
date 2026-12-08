"""OGC MCP server configuration models.

This module provides configuration models for OGC MCP servers,
extending heartwood's MCPServerSettings for platform integration.
"""

from typing import Literal

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.mcp import MCPServerSettings
from fangorn.roots.geospatial.ogc.models.types import SpatialFilterFunction


class OGCMCPServerConfig(MCPServerSettings):
    """Configuration for OGC MCP Server.

    Extends heartwood's MCPServerSettings with OGC-specific settings.
    All settings can be configured via environment variables with the
    ROOTS_OGC_ prefix.

    Environment Variables:
        ROOTS_OGC_SERVER_NAME: Server name (default: ogc-mcp-server)
        ROOTS_OGC_HOST: Server host (default: 127.0.0.1)
        ROOTS_OGC_PORT: Server port (default: 8000)
        ROOTS_OGC_TRANSPORT: Transport protocol (default: stdio)
        ROOTS_OGC_WFS_URL: WFS endpoint URL (required)
        ROOTS_OGC_WARDEN_URL: Warden service URL for auth (required)
        ROOTS_OGC_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_OGC_S3_PREFIX: S3 prefix for output (default: xylem)
        ROOTS_OGC_WFS_VERSION: WFS version override (optional)
        ROOTS_OGC_WFS_TIMEOUT: Request timeout (default: 60)
        ROOTS_OGC_WFS_BYPASS_CDN_CACHE: Read features past a CDN (default: false)
        ROOTS_OGC_MAX_DISPLAY_LAYERS: Max layers in tool description (default: 5)
        ROOTS_OGC_LIST_LAYERS_PAGE_SIZE: Page size for ListLayers (default: 10)
        ROOTS_OGC_MAX_OUTPUT: Maximum records per query (default: 1000)
        ROOTS_OGC_PAGE_VERTEX_TARGET: Target vertices per page (default: 100000)
        ROOTS_OGC_MAX_PAGE_BYTES: Byte cap per WFS page (default: 4000000)
        ROOTS_OGC_TOOL_MODE: Tool registration mode (default: per-layer)

    Tool Modes:
        per-layer: Registers one MCP tool per discovered WFS layer (e.g., QueryParks,
            QueryRoads). This improves gateway-side discoverability and enables
            semantic tool selection by LLMs. Best for endpoints with moderate layer
            counts where direct layer access is preferred.

        search: Registers a single GetFeatures tool with typename parameter plus
            ListLayers for discovery. This is the legacy behavior, suitable for
            endpoints where a generic query interface is preferred.

    Examples:
        >>> import os
        >>> os.environ["ROOTS_OGC_WFS_URL"] = "https://example.com/wfs"
        >>> os.environ["ROOTS_OGC_WARDEN_URL"] = "http://localhost:8001"
        >>> config = OGCMCPServerConfig()
        >>> config.wfs_url
        'https://example.com/wfs'
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_OGC_",
        case_sensitive=False,
        env_nested_delimiter="__",
    )

    # Must equal the server's gateway registry id (the Helm server entry's
    # `name`): generated tool names are truncated to fit that id's
    # qualified-name budget, so a mismatch silently drops long tools.
    server_name: str = Field(
        default="ogc-mcp-server",
        description=(
            "Name of the OGC MCP server. Must equal its gateway registry id "
            "(the Helm server entry's name)."
        ),
    )

    wfs_url: str = Field(
        description="WFS endpoint URL. Required.",
    )

    wfs_version: str | None = Field(
        default=None,
        description="WFS version override. Auto-negotiated if not set.",
    )

    wfs_timeout: int = Field(
        default=int(TIMEOUTS.external_operation),
        description="Request timeout in seconds.",
    )

    wfs_bypass_cdn_cache: bool = Field(
        default=False,
        description=(
            "Add a unique, ignored query parameter to GetFeature GETs so each "
            "reaches the server rather than a CDN's cached copy. Turn on for an "
            "endpoint behind a CDN whose data changes faster than the cache "
            "expires (NOAA), or a cursor resume can read a different snapshot "
            "from the first page and stop with source_changed."
        ),
    )

    discovery_max_attempts: int = Field(
        default=3,
        ge=1,
        description=(
            "Max WFS discovery attempts at startup before failing to launch. "
            "Discovery is launch-critical; transient failures are retried."
        ),
    )

    discovery_retry_base_delay: float = Field(
        default=2.0,
        ge=0.0,
        description=(
            "Base seconds for exponential backoff between discovery attempts."
        ),
    )

    wfs_supports_cql: bool = Field(
        default=True,
        description="Whether the WFS endpoint supports CQL_FILTER.",
    )

    wfs_srs_name: str = Field(
        default="EPSG:4326",
        description="Default spatial reference system.",
    )

    wfs_spatial_predicate: SpatialFilterFunction = Field(
        default=SpatialFilterFunction.BBOX,
        description=(
            "Spatial predicate used for a location filter, on the XML filter "
            "path only: an endpoint measured to apply cql_filter always gets "
            "the exact INTERSECTS, since CQL's own BBOX takes loose corners "
            "rather than a geometry. BBOX is answered from the server's "
            "bounding-box index and so stays fast on a large layer, but it "
            "matches the query geometry's extent, returning a superset of the "
            "geometry itself. Set INTERSECTS where the endpoint can afford an "
            "exact test on every geometry."
        ),
    )

    wfs_output_format: str | None = Field(
        default=None,
        description="Override for output format (skips auto-detection from GetCapabilities). "
        "If not set, format is auto-negotiated at startup. Common values: "
        "'application/json', 'GEOJSON', 'application/gml+xml; version=3.2'.",
    )

    max_display_layers: int = Field(
        default=5,
        description="Maximum layers to display in tool descriptions. "
        "If server has fewer layers, all are listed and ListLayers tool is omitted.",
    )

    list_layers_page_size: int = Field(
        default=10,
        description="Page size for ListLayers tool results.",
    )

    max_output: int = Field(
        default=1000,
        ge=1,
        description=(
            "Maximum output records per WFS query, and the default bound on the "
            "max_features tool parameter. A result landing exactly on it is "
            "reported as truncated rather than complete."
        ),
    )

    page_vertex_target: int | None = Field(
        default=100_000,
        ge=1,
        description=(
            "Target geometry vertices per WFS page. After each page the next "
            "page's feature count is resized so its vertices land near this "
            "target, bounding per-page memory on polygon-heavy layers (~20 "
            "bytes of GeoJSON per vertex). None keeps a fixed page size."
        ),
    )

    max_page_bytes: int | None = Field(
        default=4_000_000,
        ge=1,
        description=(
            "Hard cap on one WFS page's response body, enforced while it "
            "streams. An oversized page is abandoned before parsing and "
            "re-requested with half the features (down to one), so no page "
            "costs more than this in raw bytes. None disables the cap."
        ),
    )

    transport: Literal["stdio", "sse", "streamable-http"] = Field(
        default="stdio",
        description="Transport protocol for the MCP server.",
    )

    tool_mode: Literal["per-layer", "search"] = Field(
        default="per-layer",
        description="Tool registration mode. 'per-layer' registers one tool per "
        "discovered WFS layer for better gateway-side discoverability. "
        "'search' uses a single GetFeatures tool with typename parameter plus "
        "ListLayers for discovery (legacy behavior).",
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    s3_bucket: str = Field(description="S3 bucket for writing datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output datasets",
    )

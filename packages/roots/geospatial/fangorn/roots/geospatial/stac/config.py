"""Configuration for the Roots STAC MCP server."""

from typing import Literal

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class StacConfig(MCPServerSettings):
    """STAC server configuration.

    Environment Variables:
        ROOTS_STAC_HOST: Server host (default: 0.0.0.0)
        ROOTS_STAC_PORT: Server port (default: 8000)
        ROOTS_STAC_SERVER_NAME: MCP server name
        ROOTS_STAC_S3_BUCKET: S3 bucket for persisted datasets
        ROOTS_STAC_S3_PREFIX: S3 prefix for datasets (default: xylem)
        ROOTS_STAC_WARDEN_URL: Warden URL for auth
        ROOTS_STAC_CATALOG_URL: STAC catalog root URL
        ROOTS_STAC_REQUEST_TIMEOUT: HTTP request timeout in seconds
        ROOTS_STAC_MAX_DOWNLOAD_BYTES: Max bytes for a single asset download
        ROOTS_STAC_MAX_VECTOR_ASSET_BYTES: Max bytes LoadVectorAsset downloads (to disk)
        ROOTS_STAC_MAX_VECTOR_ROWS: Max features LoadVectorAsset persists
        ROOTS_STAC_VECTOR_BATCH_ROWS: Rows per batch when reading a vector asset
        ROOTS_STAC_VECTOR_PAGE_BYTES: Target bytes per page handed to storage
        ROOTS_STAC_VECTOR_FLUSH_PAGES: Pages buffered per Iceberg append for vector assets
        ROOTS_STAC_CLIENT_CERT_PATH: Client certificate path for mTLS (optional)
        ROOTS_STAC_CLIENT_KEY_PATH: Client private key path for mTLS (optional)
        ROOTS_STAC_TOOL_MODE: Tool registration mode (per-collection or discovery)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_STAC_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-geospatial-stac",
        description="MCP server name for registration",
    )

    # Storage
    s3_bucket: str = Field(description="S3 bucket for persisted datasets")
    s3_prefix: str = Field(default="xylem", description="S3 prefix for datasets")

    # Platform integration
    warden_url: str = Field(
        description="Warden service URL for platform authentication",
    )

    catalog_url: str = Field(
        description="Root URL of the STAC catalog API (e.g. https://earth-search.aws.element84.com/v1)",
    )

    request_timeout: float = Field(
        default=30.0,
        description="HTTP request timeout in seconds",
    )

    max_download_bytes: int = Field(
        # 256 MiB: comfortably above thumbnails and single COG bands, below the
        # 512Mi pod memory limit and the size where Envoy's 300s connection cap
        # would sever the transfer. Full multi-band Sentinel scenes will exceed
        # this and are rejected by design — harvest one asset at a time.
        default=256 * 1024 * 1024,
        ge=1,
        description=(
            "Maximum size in bytes for a single asset download. Assets larger "
            "than this are rejected to protect the memory-constrained pod."
        ),
    )

    max_vector_asset_bytes: int = Field(
        # 1 GiB on disk. LoadVectorAsset streams the asset to a temp file and
        # reads it in batches, so pod memory no longer scales with file size —
        # this bounds ephemeral disk and the transfer, not RAM.
        default=1024 * 1024 * 1024,
        ge=1,
        description=(
            "Maximum size in bytes of a vector/tabular asset LoadVectorAsset "
            "will download (to a temp file, not memory)."
        ),
    )

    max_vector_rows: int = Field(
        # A layer beyond this is unusable on the map (it draws 10k non-point
        # features) and slow to query; the summary says when it was truncated.
        default=250_000,
        ge=1,
        description="Maximum features LoadVectorAsset persists from one asset.",
    )

    vector_batch_rows: int = Field(
        default=10_000,
        ge=100,
        description=(
            "Rows per batch read from a vector asset. Peak memory is roughly "
            "vector_flush_pages batches (the Iceberg append buffer) plus one "
            "being decoded."
        ),
    )

    vector_page_bytes: int = Field(
        default=16 * 1024 * 1024,
        ge=64 * 1024,
        description=(
            "Target size of each page handed to storage when loading a vector "
            "asset. Bounds memory for complex geometries, whose WKT dwarfs "
            "their row count."
        ),
    )

    vector_flush_pages: int = Field(
        # One page per Iceberg append. A 10k-row page of 48-vertex polygons is
        # ~120 MB as WKT; the sink's default of 10 buffered pages OOM-killed a
        # 512Mi pod on a 240k-polygon FlatGeobuf. Costs one snapshot per page.
        default=1,
        ge=1,
        description="Pages buffered per Iceberg append when loading a vector asset.",
    )

    tool_mode: Literal["per-collection", "discovery"] = Field(
        default="per-collection",
        description=(
            "Tool registration mode. 'per-collection' discovers collections at "
            "startup and registers a dynamic query tool for each. 'discovery' "
            "registers static browsing tools (ListCollections, GetCollection, "
            "ListItems, GetItem) for manual exploration."
        ),
    )

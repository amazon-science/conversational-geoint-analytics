"""Xylem configuration models.

These configuration classes define settings for the Xylem data transport layer.
All settings are loaded from environment variables with XYLEM_* prefixes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config import BaseLoadableSettings
from fangorn.heartwood.config.timeouts import TIMEOUTS

if TYPE_CHECKING:
    from fangorn.heartwood.iceberg import IcebergCatalogConfig


class XylemConfig(BaseLoadableSettings):
    """Xylem data transport configuration.

    Environment Variables:
        XYLEM_HOME_DIR: Home directory for Xylem data (default: /tmp)
        XYLEM_S3_BUCKET: S3 bucket for data storage (optional)
        XYLEM_S3_PREFIX: S3 key prefix (default: xylem)
        XYLEM_S3_META_PREFIX: S3 metadata prefix (default: xylem/metadata)
        XYLEM_POSTGRES_DSN: PostgreSQL connection string (required)
        XYLEM_POSTGRES_POOL_SIZE: Max size of the one PostgreSQL pool shared by
            metadata, lineage and the gateway registry (default: 10)
        XYLEM_LINEAGE_MAX_CONCURRENT_TRAVERSALS: Lineage-graph traversals that
            may hold a pool connection at once, per process (default: 2)
        XYLEM_WARDEN_URL: Warden service URL for authentication (required)
        XYLEM_MCP_CONNECTION_TIMEOUT: MCP connection timeout in seconds (default: 60)
        XYLEM_MCP_INVOCATION_TIMEOUT: MCP tool invocation timeout in seconds (default: 300)
        XYLEM_MAX_PREVIEW_CHARS: Cap on a PREVIEW block kept with a receipt (default: 4000)
        XYLEM_DOWNLOAD_URL_TTL_SECONDS: Presigned download URL lifetime (default: 900)
        XYLEM_UPLOAD_URL_TTL_SECONDS: Presigned upload URL lifetime (default: 3600)
        XYLEM_UPLOAD_COMPLETE_GRACE_SECONDS: Completion window past URL expiry
            (default: 900)

    Example:
        >>> config = XylemConfig()  # Loads from environment
        >>> print(config.home_dir)
        /var/lib/xylem
    """

    model_config = SettingsConfigDict(env_prefix="XYLEM_")

    home_dir: str = Field(
        default="/tmp",  # nosec B108 - configurable default for dev
        description="Home directory for Xylem data storage",
    )
    s3_bucket: str | None = Field(
        default=None, description="S3 bucket name for data storage"
    )
    s3_prefix: str = Field(
        default="xylem", description="S3 key prefix for organizing data"
    )
    s3_meta_prefix: str = Field(
        default="x-xylem",
        description="S3 object metadata key prefix (no slashes allowed)",
    )
    postgres_dsn: str | None = Field(
        default=None,
        description="PostgreSQL connection string (required)",
    )
    postgres_pool_size: int = Field(
        default=10,
        ge=1,
        description=(
            "Max size of the one PostgreSQL pool shared by metadata, lineage "
            "and the gateway registry. 10 is the combined capacity of the two "
            "5-connection pools it replaced, so the per-worker connection "
            "budget is unchanged."
        ),
    )
    lineage_max_concurrent_traversals: int = Field(
        default=2,
        ge=1,
        description=(
            "Lineage-graph traversals that may hold a connection of the shared "
            "pool at once, per process. A deep traversal can hold one for its "
            "whole command timeout, and the pool also serves every gateway tool "
            "call, so the cap keeps lineage panels from taking all of it; a "
            "request that finds every slot taken gets a 503 after a short wait."
        ),
    )
    postgres_iam_auth: bool = Field(
        default=False,
        description=(
            "Authenticate to Postgres with per-connection IAM tokens (via "
            "Pod Identity) instead of the DSN password. Enabled in review/integ where "
            "the RDS Proxy requires IAM auth. Tokens are minted using "
            "postgres_region."
        ),
    )
    postgres_region: str | None = Field(
        default=None,
        description=(
            "AWS region for minting RDS IAM auth tokens. Falls back to the "
            "boto3-resolved region (AWS_DEFAULT_REGION/AWS_REGION) when unset."
        ),
    )
    warden_url: str = Field(
        description="Warden service URL for authentication (required)",
    )
    mcp_connection_timeout: float = Field(
        default=TIMEOUTS.mcp_connection,
        gt=0,
        description="Timeout for MCP server connections in seconds",
    )
    mcp_invocation_timeout: float = Field(
        default=TIMEOUTS.gateway_invocation,
        gt=0,
        description="Timeout for MCP tool invocations in seconds",
    )
    max_citations_per_call: int = Field(
        default=50,
        gt=0,
        description=(
            "Most block ids one ResolveCitations call accepts. Bounds the rows "
            "read from an extraction dataset and the citations one answer "
            "emits per call."
        ),
    )
    max_citation_lineage_depth: int = Field(
        default=4,
        gt=0,
        description=(
            "How many derivation steps ResolveCitations follows from the dataset "
            "it is given to find the document extraction behind it. A subset "
            "saved from a subset is a few steps; the cap keeps a deep ancestry "
            "from becoming a metadata crawl."
        ),
    )
    max_citation_lineage_nodes: int = Field(
        default=25,
        gt=0,
        description=(
            "How many datasets ResolveCitations looks at, in total, while "
            "tracing a dataset back to its document extraction."
        ),
    )
    max_citation_text_chars: int = Field(
        default=2000,
        gt=0,
        description=(
            "Cap on the block text carried on one citation. Longer text (a "
            "large table) is truncated so a citation card and the persisted "
            "chat part stay small; the full text remains in the dataset."
        ),
    )
    max_preview_chars: int = Field(
        default=4000,
        gt=0,
        description=(
            "Backstop cap on a PREVIEW-labeled tool-result block kept "
            "alongside the persisted dataset receipt. A block over this size "
            "is dropped so a mislabeled raw payload can't flood LLM context."
        ),
    )
    download_url_ttl_seconds: int = Field(
        default=900,
        gt=0,
        description=(
            "Lifetime of a presigned direct-download URL, in seconds. Long "
            "enough for a user to click through the browser's Save dialog on a "
            "slow link, short enough that a URL leaked through a log, a "
            "screenshot or a shared link is not a durable credential for "
            "workspace data. Mirrors the TTL Roots uses when it presigns a "
            "dataset read for a predictor."
        ),
    )
    upload_url_ttl_seconds: int = Field(
        default=3600,
        gt=0,
        description=(
            "Lifetime of a presigned direct-upload URL, in seconds. Longer "
            "than the download TTL because a PUT's clock covers transferring "
            "the whole file, not clicking through a Save dialog. Also the "
            "basis for the completion deadline: a PENDING upload older than "
            "this plus upload_complete_grace_seconds cannot be completed."
        ),
    )
    upload_complete_grace_seconds: int = Field(
        default=900,
        ge=0,
        description=(
            "How long after its upload URL expires a PENDING upload may still "
            "be completed. S3 checks a presigned URL's expiry when the PUT "
            "starts, not when it finishes, so a large upload begun just "
            "before expiry can land well after it; expiring at the TTL alone "
            "would orphan exactly those bytes."
        ),
    )
    iceberg_catalog_uri: SecretStr | None = Field(
        default=None,
        description="PostgreSQL DSN for PyIceberg SQL catalog",
    )
    iceberg_warehouse: str | None = Field(
        default=None,
        description="S3 URI for Iceberg warehouse root",
    )
    iceberg_iam_auth: bool = Field(
        default=False,
        description=(
            "Authenticate to the Iceberg catalog database with per-connection "
            "RDS IAM tokens (XYLEM_ICEBERG_IAM_AUTH). Set by the chart together "
            "with a passwordless XYLEM_ICEBERG_CATALOG_URI under database.iamAuth."
        ),
    )
    tool_search_embeddings_enabled: bool = Field(
        default=True,
        description=(
            "Enable semantic (embedding-based) tool search. ON by default: while "
            "the code-native agents discover data sources by introspection "
            "(``data.sources`` / ``dir()``) as the primary path, they also have a "
            "ranked ``search()`` fallback (``data.sources.search(...)`` / "
            "``capabilities.search(...)``) for when a name scan is hard — and "
            "semantic embeddings are what let that fallback bridge vocabulary a "
            "lexical match can't (e.g. 'earthquake' vs a source described as "
            "'seismic'). When enabled, tools are embedded at registration and "
            "``search_tools(query=...)`` blends cosine similarity with the "
            "lexical tsvector rank. Embedding is best-effort (needs Bedrock) and "
            "outside the DB transaction: if it fails, the tool is stored without "
            "an embedding and search degrades to lexical-only for it — never a "
            "registration failure. Set false to force lexical-only search (no "
            "Bedrock dependency)."
        ),
    )
    tool_search_embeddings_model: str = Field(
        default="amazon.nova-2-multimodal-embeddings-v1:0",
        description=(
            "Bedrock model id used to embed tools and search queries. Overridable "
            "in production via XYLEM_TOOL_SEARCH_EMBEDDINGS_MODEL — when flipping "
            "it, set XYLEM_TOOL_SEARCH_EMBEDDINGS_DIMS to the new model's output "
            "width so the dimensionality guard matches."
        ),
    )
    tool_search_embeddings_region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "XYLEM_TOOL_SEARCH_EMBEDDINGS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region for the Bedrock embeddings model — required; reads the "
            "ambient AWS region (AWS_REGION/AWS_DEFAULT_REGION), overridable via "
            "XYLEM_TOOL_SEARCH_EMBEDDINGS_REGION. The default Nova Multimodal "
            "model is not available in every region, so a cluster that cannot "
            "serve it must point this at one that can rather than inherit a "
            "region that fails every embed call with 'model identifier is "
            "invalid'. There is no default and no None: an unset region fails "
            "loudly instead of silently degrading to lexical-only search."
        ),
    )
    tool_search_embeddings_dims: int = Field(
        default=3072,
        description=(
            "Expected embedding dimensionality for the configured model (Nova "
            "Multimodal = 3072). A returned vector of a different length is "
            "rejected at embed time rather than stored — a mismatched-width "
            "vector would score cosine 0.0 for every query, i.e. 'semantic "
            "search silently stopped working'. Set 0 to disable the check (e.g. "
            "a model whose width you don't want to pin)."
        ),
    )
    tool_search_embeddings_max_attempts: int = Field(
        default=4,
        description=(
            "Total Bedrock attempts per embedding call (botocore 'standard' "
            "retry mode: one initial call plus retries with exponential "
            "backoff). Embedding runs at registration in a small sequential "
            "batch, off the search hot path, so the aim is to ride out transient "
            "throttling/5xx rather than minimise latency. When attempts are "
            "exhausted the call degrades to None (lexical-only) rather than "
            "failing registration. Set 1 to disable retries. Override via "
            "XYLEM_TOOL_SEARCH_EMBEDDINGS_MAX_ATTEMPTS."
        ),
    )
    tool_search_embeddings_connect_timeout: float = Field(
        default=TIMEOUTS.health_check,
        description=(
            "Per-attempt TCP connect timeout (seconds) for the Bedrock "
            "embeddings client. Defaults to the platform health-check tier so a "
            "Bedrock endpoint that is not accepting connections fails fast into "
            "the lexical-only degrade instead of hanging registration. Override "
            "via XYLEM_TOOL_SEARCH_EMBEDDINGS_CONNECT_TIMEOUT."
        ),
    )
    tool_search_embeddings_read_timeout: float = Field(
        default=TIMEOUTS.external_request,
        description=(
            "Per-attempt read timeout (seconds) for a single Bedrock embedding "
            "call. Defaults to the platform external-request tier (one external "
            "attempt). Override via XYLEM_TOOL_SEARCH_EMBEDDINGS_READ_TIMEOUT."
        ),
    )

    def iceberg_config(self) -> "IcebergCatalogConfig | None":
        """Build an ``IcebergCatalogConfig`` if both fields are set."""
        from fangorn.heartwood.iceberg import IcebergCatalogConfig

        return IcebergCatalogConfig.from_fields(
            self.iceberg_catalog_uri,
            self.iceberg_warehouse,
            iam_auth=self.iceberg_iam_auth,
        )


class DuckDBConfig(BaseLoadableSettings):
    """DuckDB connection pool configuration.

    Environment Variables:
        XYLEM_DUCKDB_POOL_SIZE: Number of connections in pool (default: 2)
        XYLEM_DUCKDB_THREAD_LIMIT: Threads per DuckDB worker (default: 4)
        XYLEM_DUCKDB_MEMORY_LIMIT_GB: Memory limit in GB (default: 8)
        XYLEM_DUCKDB_TEMP_DIR_LIMIT_GB: Temp directory size limit in GB (default: 10)
        XYLEM_DUCKDB_QUEUE_WAIT_TIME: Queue wait timeout in seconds (default: 30)
        XYLEM_DUCKDB_QUERY_TIMEOUT: Query execution timeout in seconds (default: 120)
        XYLEM_DUCKDB_MAX_QUEUED: Maximum queued queries (default: 100)
        XYLEM_DUCKDB_EXTENSIONS: Comma-separated list of extensions (default: aws,httpfs,spatial)
        XYLEM_DUCKDB_S3_REGION: S3 region (optional)
        XYLEM_DUCKDB_S3_ENDPOINT: S3 endpoint URL (optional)
        XYLEM_DUCKDB_S3_USE_SSL: Use TLS for the custom S3 endpoint (optional)
        XYLEM_DUCKDB_S3_CA_CERT_FILE: PEM CA bundle for endpoint verification

    Example:
        >>> config = DuckDBConfig()
        >>> print(config.pool_size)
        2
    """

    model_config = SettingsConfigDict(env_prefix="XYLEM_DUCKDB_")

    pool_size: int = Field(
        default=2, ge=1, description="Pool size for DuckDB connection pool"
    )
    thread_limit: int = Field(
        default=4, ge=1, description="Threads allocated to DuckDB worker"
    )
    memory_limit_gb: int = Field(
        default=8, ge=1, description="Memory allocated to DuckDB worker in GB"
    )
    temp_dir_limit_gb: int = Field(
        default=10,
        ge=1,
        description="Max size of temporary directory for spilling in GB",
    )
    queue_wait_time: int = Field(
        default=int(TIMEOUTS.query_queue_wait),
        gt=0,
        description="Time to wait for a query to be processed in seconds",
    )
    query_timeout: int = Field(
        default=int(TIMEOUTS.query_execution),
        gt=0,
        description="Time to wait for a query to run in seconds",
    )
    max_queued: int = Field(
        default=100, ge=1, description="Maximum number of queries to queue"
    )
    setup_statements: list[str] = Field(
        default_factory=list,
        description="SQL statements to run on connection initialization",
    )
    extensions: list[str] = Field(
        default=["aws", "httpfs", "spatial"],
        description="List of DuckDB extensions to load",
    )
    s3_region: str | None = Field(
        default=None, description="S3 region (usually auto-detected)"
    )
    s3_endpoint: str | None = Field(
        default=None, description="S3 endpoint URL (e.g., s3.us-east-1.amazonaws.com)"
    )
    s3_use_ssl: bool | None = Field(
        default=None,
        description="Use TLS for a custom S3 endpoint (inferred from URL if unset)",
    )
    s3_ca_cert_file: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "XYLEM_DUCKDB_S3_CA_CERT_FILE",
            "SSL_CERT_FILE",
            "CA_BUNDLE_PATH",
        ),
        description="PEM CA bundle for custom S3 endpoint verification",
    )


class XylemServerConfig(BaseLoadableSettings):
    """Xylem API server configuration.

    Environment Variables:
        XYLEM_HOST: Server host address (default: 0.0.0.0)
        XYLEM_PORT: Server port (default: 8000)
        XYLEM_DEBUG: Enable debug mode with auto-reload (default: false)

    Example:
        >>> config = XylemServerConfig()
        >>> print(config.port)
        8000
    """

    model_config = SettingsConfigDict(env_prefix="XYLEM_")

    host: str = Field(
        default="0.0.0.0",  # nosec B104 - configurable bind address
        description="Server host address",
    )
    port: int = Field(default=8000, ge=1, le=65535, description="Server port")
    debug: bool = Field(default=False, description="Enable debug mode with auto-reload")
    timeout_keep_alive: int = Field(
        default=305,
        ge=1,
        description=(
            "Seconds `xylem-server` (main()) keeps an idle HTTP connection open. "
            "Read only by main(): a deployed Xylem runs under the uvicorn CLI, "
            "whose keep-alive the chart sets from global.serverKeepAliveSeconds, "
            "so setting XYLEM_TIMEOUT_KEEP_ALIVE on a pod has no effect. Keep it "
            "above the gateway's upstream connectionIdleTimeout, or Envoy reuses "
            "a connection the server just closed (an intermittent 503 UC)."
        ),
    )


class CorrelationConfig(BaseLoadableSettings):
    """Spatial-temporal correlation analysis configuration.

    Environment Variables:
        XYLEM_CORRELATION_MAX_ITEMS: Maximum items to correlate (default: 10000000)
        XYLEM_CORRELATION_TRANSITIVE_TIME_WINDOWS: Enable transitive time windows (default: true)

    Example:
        >>> config = CorrelationConfig()
        >>> print(config.max_items)
        10000000
    """

    model_config = SettingsConfigDict(env_prefix="XYLEM_CORRELATION_")

    max_items: int = Field(
        default=10_000_000,
        ge=1,
        description="Maximum number of items that can be correlated (M * N product)",
    )
    transitive_time_windows: bool = Field(
        default=True,
        description="Allow expanding time windows through transitive correlation",
    )

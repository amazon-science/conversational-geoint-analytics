"""Configuration for DuckDB connection pool.

This module provides Pydantic settings for configuring the AsyncDuckDBPool.
"""

from pydantic import BaseModel, Field

from fangorn.heartwood.config.timeouts import TIMEOUTS


class DuckDBPoolConfig(BaseModel):
    """DuckDB pool configuration.

    This is a plain BaseModel (not Settings) so it can be embedded in
    service-specific configuration classes that handle environment variables.

    Attributes:
        memory_limit_gb: DuckDB memory limit in GB
        pool_size: Number of connections in the pool
        thread_limit: Number of threads per connection
        temp_dir_limit_gb: Temp directory size limit in GB
        query_timeout: Query timeout in seconds
        queue_wait_time: Time to wait for available connection in seconds
        extensions: DuckDB extensions to load
        s3_region: AWS region for S3 access
        s3_endpoint: Custom S3 endpoint (for MinIO, etc.)
        s3_use_ssl: Whether DuckDB uses TLS for a custom S3 endpoint
        s3_ca_cert_file: PEM CA bundle for custom S3 endpoint verification
        home_dir: Base directory for DuckDB files
    """

    memory_limit_gb: int = Field(
        default=8,
        ge=1,
        description="DuckDB memory limit in GB",
    )
    pool_size: int = Field(
        default=2,
        ge=1,
        le=16,
        description="Number of connections in the pool",
    )
    thread_limit: int = Field(
        default=4,
        ge=1,
        description="Number of threads per connection",
    )
    temp_dir_limit_gb: int = Field(
        default=10,
        ge=1,
        description="Temp directory size limit in GB",
    )
    query_timeout: int = Field(
        default=int(TIMEOUTS.query_execution),
        ge=1,
        description="Query timeout in seconds",
    )
    queue_wait_time: int = Field(
        default=int(TIMEOUTS.query_queue_wait),
        ge=1,
        description="Time to wait for available connection in seconds",
    )
    extensions: list[str] = Field(
        default=["spatial", "httpfs", "aws", "h3", "iceberg", "avro"],
        description="DuckDB extensions to load",
    )
    s3_region: str | None = Field(
        default=None,
        description="AWS region for S3 access",
    )
    s3_endpoint: str | None = Field(
        default=None,
        description="Custom S3 endpoint (for MinIO, etc.)",
    )
    s3_use_ssl: bool | None = Field(
        default=None,
        description="Use TLS for a custom S3 endpoint (inferred from URL if unset)",
    )
    s3_ca_cert_file: str | None = Field(
        default=None,
        description="PEM CA bundle for custom S3 endpoint verification",
    )
    home_dir: str = Field(
        default="/tmp",  # nosec B108 - configurable default
        description="Base directory for DuckDB files",
    )

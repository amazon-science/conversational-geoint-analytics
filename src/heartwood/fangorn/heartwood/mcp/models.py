"""MCP server configuration models.

This module provides base configuration and content type models for MCP servers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator

from fangorn.heartwood.config import BaseLoadableSettings

if TYPE_CHECKING:
    from fangorn.heartwood.iceberg import IcebergCatalogConfig


class MCPServerSettings(BaseLoadableSettings):
    """Base MCP server configuration loaded from environment variables.

    Environment Variables:
        SERVER_NAME: Name of the MCP server (default: "mcp-server")
        HOST: Server host address (default: "127.0.0.1")
        PORT: Server port number (default: 8000)
        TRANSPORT: Transport protocol - stdio, sse, or streamable-http (default: "streamable-http")
        INSTRUCTIONS: Optional server instructions

    Example:
        >>> config = MCPServerSettings()
    """

    server_name: str = "mcp-server"
    """Name of the MCP server."""

    host: str = "127.0.0.1"
    """Server host address."""

    port: int = 8000
    """Server port number."""

    transport: Literal["stdio", "sse", "streamable-http"] = "streamable-http"
    """Transport protocol for the MCP server."""

    timeout_graceful_shutdown: int = 85
    """Seconds uvicorn waits for in-flight requests to finish on SIGTERM before
    forcing exit. Kept just under the pod's terminationGracePeriodSeconds (90s)
    so uvicorn drains and exits before the kubelet SIGKILLs it — otherwise a
    long request (e.g. paginated external fetch) is cut off when consolidation
    drains the node. Overridable via TIMEOUT_GRACEFUL_SHUTDOWN."""

    timeout_keep_alive: int = 125
    """Seconds uvicorn keeps an idle HTTP connection open before closing it.

    MUST exceed the gateway's upstream ``connectionIdleTimeout`` (Envoy Gateway
    BackendTrafficPolicy — 120s for the roots MCP routes). Envoy pools and reuses
    upstream connections; if uvicorn closes an idle connection FIRST (its default
    is only 5s), Envoy can dispatch a request onto that just-reaped connection and
    the upstream RSTs it before responding — surfacing to the client as an
    intermittent ``503 UC`` (``upstream_reset_before_response_started``). Keeping
    uvicorn's keep-alive above Envoy's idle timeout closes that race: the pooled
    connection is always torn down by Envoy, never out from under it. Overridable
    via TIMEOUT_KEEP_ALIVE."""

    max_request_body_size: int = 4 * 1024 * 1024
    """Maximum allowed request body size in bytes (default 4 MiB).
    Entmoot raises this for large tool results; roots servers keep the default."""

    max_inline_result_bytes: int = 4 * 1024 * 1024
    """Ceiling on a result a tool may hand back inline, in bytes (default 4 MiB).

    Above it the tool returns a handle only. Whether that reaches the agent as a
    catchable error depends on the consuming verb: one that frames the result
    raises, one that returns the handle unframed has to say so in the tool's own
    summary. Per server, because what a server produces differs: a scalar
    aggregation and a polygon layer of the same row count cost very different
    amounts to carry.

    The default is a budget against two limits downstream, both configured
    elsewhere, so re-run the arithmetic if either moves. The binding one is the
    chat sandbox's cross-turn namespace: variables are cloudpickled and base64'd
    under ``ENTMOOT_CHAT_SESSION_NAMESPACE_MAX_BYTES`` (8 MiB), and a DataFrame's
    encoded blob runs about 1.33x its in-memory footprint, so much over 6 MiB
    cannot survive a turn boundary at all — the slice is skipped silently, and
    inlining more than fits buys an agent rows it loses next turn. The second is
    worker memory: the sandbox runs in-process in the entmoot worker
    (``entmootWorker`` in the Helm values — the chart default is 2 GiB at
    ``concurrency: 8``, so ≈256 MiB per job; an environment that raises it has
    more headroom, not less) and rebuilding a frame from inlined JSON peaks near 9x the
    frame's footprint. At 4 MiB a maximal result encodes to about two thirds of
    the namespace cap and peaks near 38 MiB in the worker, while still carrying
    every reduction an agent asks for — an 85k-row scalar aggregation fits."""

    instructions: str | None = None
    """Optional instructions for the MCP server."""

    iceberg_catalog_uri: SecretStr | None = None
    """PostgreSQL DSN for PyIceberg SQL catalog."""

    iceberg_warehouse: str | None = None
    """S3 URI for Iceberg warehouse."""

    iceberg_iam_auth: bool = False
    """Authenticate to the Iceberg catalog database with per-connection RDS IAM
    tokens (``ROOTS_<TYPE>_ICEBERG_IAM_AUTH``). The chart sets it together with
    a passwordless ``ROOTS_<TYPE>_ICEBERG_CATALOG_URI`` under ``database.iamAuth``."""

    client_cert_path: str | None = None
    """Client certificate (PEM) path for mutual TLS to an upstream that
    authenticates the caller with a client cert (e.g. an NPE cert). Set together
    with ``client_key_path`` or not at all. A connector passes both to its HTTP
    client as ``cert=(cert, key)``; the chart's per-server ``clientCert`` block
    mounts a secret and sets ``ROOTS_<TYPE>_CLIENT_CERT_PATH`` / ``_KEY_PATH``.
    The upstream's SERVER cert is trusted separately via the global CA bundle."""

    client_key_path: str | None = None
    """Client private key (PEM) path matching ``client_cert_path``."""

    ca_bundle_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SSL_CERT_FILE", "CA_BUNDLE_PATH"),
    )
    """PEM CA bundle used to trust upstream SERVER certs. Chart-injected as
    ``SSL_CERT_FILE`` (the OpenSSL-ecosystem convention), so it lives in the
    config layer alongside the mTLS pair rather than being read from
    ``os.environ`` at each call site. ``CA_BUNDLE_PATH`` is accepted too."""

    def iceberg_config(self) -> "IcebergCatalogConfig | None":
        """Build an ``IcebergCatalogConfig`` if both fields are set."""
        from fangorn.heartwood.iceberg import IcebergCatalogConfig

        return IcebergCatalogConfig.from_fields(
            self.iceberg_catalog_uri,
            self.iceberg_warehouse,
            iam_auth=self.iceberg_iam_auth,
        )

    def client_cert(self) -> tuple[str, str] | None:
        """Build the mTLS ``(cert, key)`` pair for ``httpx``, or None if unset.

        The both-or-neither validator guarantees the pair is consistent, so a
        set cert path implies the key path is also set.
        """
        if not self.client_cert_path:
            return None
        return (self.client_cert_path, self.client_key_path)

    def mtls_cert(self) -> tuple[str, str] | None:
        """Validate the mounted TLS material and return the httpx ``cert`` pair.

        Runs ``verify_tls_material`` (fail-loud on a broken cert, mismatched
        key, or truncated CA bundle) and then returns the ``(cert, key)`` pair
        for ``cert=`` — or None when no client cert is configured. One verb per
        lifespan replaces the separate verify-then-``client_cert()`` block, so a
        new connector cannot forget the startup validation.

        Raises:
            ValueError: If the configured cert/key/CA material is invalid.
        """
        from fangorn.heartwood.mcp.tls import verify_tls_material

        verify_tls_material(
            client_cert_path=self.client_cert_path,
            client_key_path=self.client_key_path,
            ca_bundle_path=self.ca_bundle_path,
        )
        return self.client_cert()

    @model_validator(mode="after")
    def _check_mtls_pair(self) -> "MCPServerSettings":
        """mTLS needs both halves — reject a cert without its key or vice versa.

        A half-configured pair silently does a plain TLS handshake and fails at
        the upstream with an opaque 4xx, so reject it at load time.
        """
        has_cert = bool(self.client_cert_path)
        has_key = bool(self.client_key_path)
        if has_cert != has_key:
            raise ValueError(
                "client_cert_path and client_key_path must both be set or both unset"
            )
        return self

    model_config = {
        "env_prefix": "",  # Allow both prefixed and non-prefixed env vars
    }

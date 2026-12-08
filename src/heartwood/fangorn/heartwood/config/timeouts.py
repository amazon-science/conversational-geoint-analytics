"""Platform-wide timeout budget for Fangorn services.

Defines canonical timeout tiers used across the platform. All services should
import these values instead of defining their own constants — this ensures the
timeout chain is coherent end-to-end.

Timeout ladder (outer must exceed inner):

    pytest/client → Envoy → Xylem gateway → Roots server → External API

Each tier accounts for retries, overhead, and back-pressure at the layer below.
For example, EXTERNAL (90s) allows a roots server to retry a 30s external call
twice with headroom for connection overhead.

Environment Variables:
    FANGORN_TIMEOUT_HEALTH_CHECK: Health probe timeout (default: 5)
    FANGORN_TIMEOUT_INTERNAL_FAST: Fast internal calls (default: 10)
    FANGORN_TIMEOUT_INTERNAL_STANDARD: Standard internal calls (default: 30)
    FANGORN_TIMEOUT_MCP_CONNECTION: MCP session establishment (default: 60)
    FANGORN_TIMEOUT_EXTERNAL_REQUEST: Single external API attempt (default: 30)
    FANGORN_TIMEOUT_EXTERNAL_OPERATION: Full external operation with retries (default: 90)
    FANGORN_TIMEOUT_GATEWAY_INVOCATION: Xylem gateway proxy (default: 300)
    FANGORN_TIMEOUT_LLM_INVOCATION: Bedrock call (default: 300)
    FANGORN_TIMEOUT_AGENT_TOOL_CALL: Entmoot per-tool budget (default: 120)
    FANGORN_TIMEOUT_AGENT_EXECUTION: Full agent plan (default: 1800)
    FANGORN_TIMEOUT_QUERY_EXECUTION: DuckDB query (default: 300)
    FANGORN_TIMEOUT_QUERY_QUEUE_WAIT: DuckDB pool wait (default: 60)
    FANGORN_TIMEOUT_RETRY_AFTER_TRANSIENT: 503 Retry-After, transient (default: 1)
    FANGORN_TIMEOUT_RETRY_AFTER_DEPENDENCY: 503 Retry-After, upstream (default: 2)
"""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.base import BaseLoadableSettings


class TimeoutTiers(BaseLoadableSettings):
    """Platform timeout tiers in seconds.

    Configurable via FANGORN_TIMEOUT_* environment variables. These represent
    the *per-operation* budget at each layer of the stack. They are NOT
    cumulative — each tier is independent and should be used at the
    appropriate call site.

    The invariant is: inner timeouts < outer timeouts, so failures surface
    as structured errors rather than raw cancellations.
    """

    model_config = SettingsConfigDict(env_prefix="FANGORN_TIMEOUT_")

    # Internal service-to-service (within cluster)
    health_check: float = Field(
        default=5.0,
        description="Health probes, readiness checks, warm-up calls",
    )

    internal_fast: float = Field(
        default=10.0,
        description="Fast internal calls: auth checks, metadata lookups, "
        "config fetches. Warden authorize, schema reads.",
    )

    internal_standard: float = Field(
        default=30.0,
        description="Standard internal calls: database queries, S3 reads, "
        "service-to-service RPCs that don't hit external networks.",
    )

    # MCP connection and session management
    mcp_connection: float = Field(
        default=60.0,
        description="MCP session establishment: TCP connect + TLS + "
        "initialize handshake + list_tools warm-up.",
    )

    # External service calls (roots → third-party APIs)
    external_request: float = Field(
        default=30.0,
        description="Single HTTP request to an external API (ESRI, OGC). "
        "This is the per-attempt timeout before retry.",
    )

    external_operation: float = Field(
        default=90.0,
        description="Complete external operation including retries. "
        "Budget: 3 attempts × 30s request timeout = 90s.",
    )

    # Gateway invocation (Xylem → Roots MCP tool call)
    gateway_invocation: float = Field(
        default=300.0,
        description="Xylem gateway proxying a tool call to a roots server. "
        "Must exceed llm_invocation so KServe predictions routed through "
        "the gateway are not killed mid-inference.",
    )

    # Agent execution (long-running)
    llm_invocation: float = Field(
        default=300.0,
        description="Single LLM API call (Bedrock). Accounts for "
        "large-context input processing + full output generation.",
    )

    agent_tool_call: float = Field(
        default=120.0,
        description="Entmoot per-tool-call budget. Must be less than "
        "gateway_invocation so xylem surfaces structured errors.",
    )

    agent_execution: float = Field(
        default=1800.0,
        description="End-to-end agent execution. "
        "30 minutes covers multi-step plans with fan-out.",
    )

    # Query execution
    query_execution: float = Field(
        default=300.0,
        description="DuckDB analytical query execution. High default covers "
        "multi-table joins, spatial aggregations, and large scans.",
    )

    query_queue_wait: float = Field(
        default=60.0,
        description="Time waiting for a DuckDB connection from the pool.",
    )

    # Client retry hints (Retry-After).
    # Unlike the tiers above, these are not call budgets — they are the
    # backoff advertised TO a client in a 503 Retry-After header. They belong
    # here so the values are declared and tunable in one place rather than
    # floating at each raise site.

    retry_after_transient: int = Field(
        default=1,
        description="Retry-After for a fault expected to clear immediately: "
        "a not-yet-warm dependency or a transient store error mid-request "
        "(pool exhaustion, statement timeout, failover).",
    )

    retry_after_dependency: int = Field(
        default=2,
        description="Retry-After for an unavailable upstream dependency that "
        "needs time to recover, e.g. a failed JWKS fetch from the IdP.",
    )


TIMEOUTS = TimeoutTiers()
"""Singleton instance loaded from FANGORN_TIMEOUT_* env vars with defaults.

Import and use directly:
    from fangorn.heartwood.config.timeouts import TIMEOUTS

    client = httpx.AsyncClient(timeout=TIMEOUTS.internal_standard)

Override per-environment via Helm values or .env:
    FANGORN_TIMEOUT_GATEWAY_INVOCATION=300
"""

"""Configuration for the Roots Capabilities worker.

``roots-mlops-capabilities`` wraps deployed KServe endpoints as MCP tools.
It owns the ``capabilities`` Postgres schema: ``capabilities.capabilities``
is the source of truth for every registered capability, and
``capabilities.capability_versions`` keeps each one's registration history.
At startup it reads the capabilities and materializes one MCP tool per row,
and it forwards invocations as thin HTTP POSTs to the corresponding KServe
predictor.
"""

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.mcp import MCPServerSettings
from fangorn.heartwood.utils.naming import CAPABILITIES_SERVER_ID


class CapabilitiesConfig(MCPServerSettings):
    """roots-mlops-capabilities worker configuration.

    Environment variables (``ROOTS_CAPABILITIES_`` prefix):

    - ``HOST`` / ``PORT`` — server bind (inherited)
    - ``SERVER_NAME`` — MCP server id (default ``roots-mlops-capabilities``)
    - ``POSTGRES_DSN`` — Postgres connection string (required)
    - ``XYLEM_URL`` — Xylem base URL; used to trigger the gateway refresh
      that re-introspects this server's tool list after register/delete
    - ``KSERVE_NAMESPACE`` — namespace hosting the KServe InferenceServices
      (default ``fangorn-mlops``)
    - ``PREDICT_TIMEOUT`` — HTTP timeout for a predict call in seconds
    - ``WARDEN_URL`` — Warden service URL (required, via
      :class:`MCPServerSettings`)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_CAPABILITIES_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default=CAPABILITIES_SERVER_ID,
        description="MCP server name for registration",
    )

    # Postgres — the capability catalogue is authoritative here, not in Xylem.
    postgres_dsn: SecretStr = Field(
        description="PostgreSQL connection string for the capabilities schema",
    )
    db_iam_auth: bool = Field(
        default=False,
        description=(
            "Authenticate to Postgres with per-connection IAM tokens (via "
            "Pod Identity) instead of the DSN password. Enabled in review/integ where "
            "the RDS Proxy requires IAM auth. Tokens are minted using "
            "db_region."
        ),
    )
    db_region: str | None = Field(
        default=None,
        description=(
            "AWS region for minting RDS IAM auth tokens. Falls back to the "
            "boto3-resolved region (AWS_DEFAULT_REGION/AWS_REGION) when unset."
        ),
    )

    # Storage — inherited shape so the server can emit audit / future blob
    # outputs through the shared pattern. Capability registration itself
    # does not write to S3.
    s3_bucket: str = Field(
        default="",
        description=(
            "Data bucket. Not an output location — this server writes no "
            "datasets — but it IS half of the workspace read boundary "
            "enforced on request-supplied dataset locations. Empty means the "
            "boundary cannot be computed and dataset-reference invocations "
            "are refused outright (see validate_dataset_refs)."
        ),
    )
    s3_prefix: str = Field(
        default="xylem",
        description=(
            "Prefix for this server's OWN future S3 output. Not the data "
            "boundary — the chart scopes this per server, so it does not "
            "name where datasets live. Use ``data_prefix`` for that."
        ),
    )
    data_prefix: str = Field(
        default="xylem",
        description=(
            "Prefix under which workspace DATASETS live, i.e. the other half "
            "of the read boundary. Must match the prefix xylem writes with "
            "(XYLEM_S3_PREFIX) and the one mlops bakes into the predictor's "
            "FANGORN_WORKSPACE_PREFIX (ROOTS_MLOPS_S3_PREFIX); a mismatch "
            "refuses every legitimate dataset handle."
        ),
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )
    xylem_url: str = Field(
        default="http://fangorn-xylem:8005",
        description=(
            "Base URL for Xylem's REST API. Used to POST "
            "``/api/v1/gateway/servers/roots-mlops-capabilities/refresh`` after "
            "register/delete so the Xylem tool registry picks up the "
            "new MCP tool list."
        ),
    )

    kserve_namespace: str = Field(
        default="fangorn-mlops",
        description="Kubernetes namespace hosting KServe InferenceServices.",
    )
    predict_timeout: float = Field(
        default=TIMEOUTS.llm_invocation,
        ge=1.0,
        le=600.0,
        description="HTTP timeout (seconds) for predict calls.",
    )
    invoke_ready_timeout: float = Field(
        default=10.0,
        ge=0.0,
        le=120.0,
        description=(
            "Max seconds an invocation retries a predictor that has not "
            "accepted the request (connect failure, 503, or 404 while the "
            "model loads) before failing with CAPABILITY_NOT_READY. A response "
            "cut off part way is retried once within the same time. 0 disables "
            "retries."
        ),
    )
    invoke_poll_interval: float = Field(
        default=0.5,
        ge=0.1,
        le=10.0,
        description="Seconds between invocation retries of a not-ready predictor.",
    )
    evaluation_batch_size: int = Field(
        default=128,
        ge=1,
        le=1000,
        description=(
            "Maximum holdout rows sent to a tabular candidate endpoint in one "
            "evaluation request. Smaller batches limit predictor memory; larger "
            "ones reduce request overhead."
        ),
    )
    evaluation_max_rows: int = Field(
        default=10_000,
        ge=1,
        le=100_000,
        description=(
            "Maximum holdout rows one candidate evaluation reads. Refuse a "
            "larger holdout before invoking its endpoint, so one MCP request "
            "cannot monopolize the server."
        ),
    )
    smoke_ready_timeout: float = Field(
        default=90.0,
        ge=0.0,
        le=600.0,
        description=(
            "Max seconds the register-time smoke test polls for a freshly "
            "deployed predictor to start serving before treating it as "
            "unreachable. 0 disables polling (one-shot). Raise on clusters "
            "with slow image pulls; closes the deploy->register warmup race."
        ),
    )
    smoke_poll_interval: float = Field(
        default=3.0,
        ge=0.1,
        le=60.0,
        description="Seconds between register-time smoke-test readiness polls.",
    )
    xylem_refresh_max_attempts: int = Field(
        default=4,
        ge=1,
        description=(
            "Max attempts to publish a freshly registered tool into the gateway "
            "registry (Xylem refresh) before reporting it undiscoverable. Raise "
            "on clusters with slow membership propagation."
        ),
    )
    xylem_refresh_backoff_seconds: float = Field(
        default=1.5,
        ge=0.0,
        description=(
            "Base seconds for linear backoff between gateway-refresh attempts "
            "(attempt N waits N times this)."
        ),
    )
    xylem_refresh_deadline_seconds: float = Field(
        default=20.0,
        ge=1.0,
        le=60.0,
        description=(
            "Overall wall-clock budget for the gateway-refresh publish across "
            "all attempts and their backoff. Keep this plus smoke_ready_timeout "
            "comfortably under TIMEOUTS.agent_tool_call: a first registration "
            "can spend the full smoke_ready_timeout before this publish runs, "
            "and if the sum reaches the per-tool-call budget the caller is "
            "cancelled before the discoverability warning is returned. This is "
            "a convention the operator maintains when tuning either timeout, "
            "not a bound enforced here."
        ),
    )

    # Endpoint reaper: deletes InferenceServices no capability uses. The chart
    # sets these from mlops.reaper.
    reaper_enabled: bool = Field(
        default=True,
        description=(
            "Delete InferenceServices no capability uses, once they are stuck "
            "or stale. An endpoint a capability uses is never deleted."
        ),
    )
    reaper_interval_seconds: float = Field(
        default=600.0,
        ge=10.0,
        description="Seconds between endpoint reaper sweeps.",
    )
    reaper_unhealthy_after_minutes: float = Field(
        default=30.0,
        gt=0.0,
        description=(
            "Age in minutes past which an unused endpoint that is not ready, "
            "and has no ready predictor pod, is deleted."
        ),
    )
    reaper_unused_after_hours: float = Field(
        default=24.0,
        gt=0.0,
        description=(
            "Age in hours past which any unused endpoint is deleted, healthy or "
            "not. Keep it well above a build's deploy-to-register time."
        ),
    )
    release: str = Field(
        default="",
        validation_alias="FANGORN_RELEASE",
        description=(
            "The commit the platform was deployed from, recorded on every "
            "candidate version. PublishCapabilityVersion refuses a version "
            "without one, so a deploy that sets no release cannot publish."
        ),
    )
    publish_drain_seconds: float = Field(
        default=900.0,
        ge=0.0,
        description=(
            "Seconds the endpoint of a version that PublishCapabilityVersion "
            "replaced keeps serving calls made before the swap. The endpoint "
            "reaper deletes it on its first sweep after that. Keep it above "
            "predict_timeout plus invoke_ready_timeout."
        ),
    )

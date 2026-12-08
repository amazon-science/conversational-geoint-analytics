"""Configuration for Entmoot agent orchestration service.

Every setting is an ``ENTMOOT_``-prefixed environment variable (see
``model_config``). The authoritative name, type, default, and rationale for
each live on the ``Field(...)`` definitions below — this docstring deliberately
does not restate them, so there is nothing here to drift out of sync.
"""

from typing import Annotated, Literal, Self

from pydantic import (
    AliasChoices,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from fangorn.entmoot.constants import DEFAULT_TOOL_INVOCATION_TIMEOUT
from fangorn.heartwood.config.timeouts import TIMEOUTS

# Worker pool sizing (db_worker_pool_size unset). Each running job holds at
# most one store connection per statement, plus one overlapping write from
# parallel tool calls or offload; no statement holds its connection for more
# than a quarter second (docs/investigations/db-command-timeout-audit.md).
WORKER_DB_CONNECTIONS_PER_JOB = 2
# Beyond the jobs: the autoclaim loop, lease/heartbeat writes and the startup
# schema checks.
WORKER_DB_POOL_HEADROOM = 2


class EntmootConfig(BaseSettings):
    """Configuration for Entmoot service.

    Executor constructor defaults should reference this class via
    ``EntmootConfig.model_fields["field"].default`` so that magic
    numbers live in one place.
    """

    model_config = SettingsConfigDict(
        env_prefix="ENTMOOT_",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    host: str = Field(
        default="127.0.0.1",
        description="The address ``entmoot-server`` binds: loopback unless "
        "ENTMOOT_HOST says otherwise. Containers run uvicorn with their own "
        "``--host``.",
    )
    port: int = Field(default=8020, ge=1, le=65535, description="Service port")
    debug: bool = Field(default=False, description="Enable debug mode")

    mlops_enabled: bool = Field(
        default=False,
        description="Whether the MLOps stack (roots-mlops-training/kserve/capabilities) is "
        "deployed. Mirrors the chart's features.mlops.enabled. When false, the "
        "chat agent is not offered the automl skill and the ml, automl and builds "
        "SDK scopes are withheld, so it never activates a playbook whose build "
        "would fail against absent servers.",
    )

    xylem_url: str = Field(
        default="http://localhost:8000",
        description="Xylem gateway URL",
    )
    warden_url: str = Field(
        default="http://localhost:8010",
        description="Warden authorization URL",
    )

    postgres_dsn: SecretStr = Field(
        default="postgresql://postgres:postgres@localhost:5432/fangorn",
        description="PostgreSQL connection string for every entmoot store",
    )
    db_pool_size: int = Field(
        default=10,
        ge=2,
        description="Maximum connections in the API process's one PostgreSQL pool, "
        "shared by every store (agents, sessions, scripts, alerts, LLM settings, "
        "model catalog). The worker is sized by db_worker_pool_size; the "
        "scheduler uses a fixed 1..2. Replaces the retired "
        "per-store ENTMOOT_DB_{AGENT,CHAT,SCRIPT,ALERT,OFFLOAD,LLM_SETTINGS,"
        "MODEL_CATALOG}_POOL_SIZE settings, which are no longer read. No entmoot "
        "statement holds a connection for more than a quarter second "
        "(docs/investigations/db-command-timeout-audit.md), so this is sized for "
        "concurrency, not statement duration.",
    )
    db_worker_pool_size: int | None = Field(
        default=None,
        ge=2,
        description="Maximum connections in the worker's one PostgreSQL pool, "
        "shared by every store its jobs use. Unset derives it from "
        "worker_concurrency: worker_concurrency × WORKER_DB_CONNECTIONS_PER_JOB "
        "(2) + WORKER_DB_POOL_HEADROOM (2), i.e. 18 at the default concurrency. "
        "An explicit value must be at least worker_concurrency + "
        "WORKER_DB_POOL_HEADROOM, so every running job can hold a connection.",
    )
    db_pool_min_size: int = Field(
        default=2,
        ge=0,
        description="Connections the shared PostgreSQL pool opens eagerly — the "
        "highest floor of the former per-store pools (the agent store's).",
    )
    skill_description_max_chars: int = Field(
        default=2000,
        gt=0,
        description="Cap on a skill's description. Every enabled skill's "
        "description sits in every chat system prompt.",
    )
    skill_instructions_max_chars: int = Field(
        default=100_000,
        gt=0,
        description="Cap on a skill's instructions, loaded into context only "
        "when the agent activates the skill.",
    )
    workspace_skills_max: int = Field(
        default=50,
        gt=0,
        description="Cap on the skills one workspace's owners can save. Each "
        "enabled one's description sits in every chat system prompt there.",
    )
    context_max_chars: int = Field(
        default=20_000,
        gt=0,
        description="Cap on the combined body of all enabled context blocks, "
        "which are appended to every chat system prompt.",
    )
    system_prompt_max_chars: int = Field(
        default=100_000,
        gt=0,
        description="Cap on an admin override of the chat base prompt template.",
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
            "AWS region for minting RDS IAM auth tokens. Distinct from "
            "aws_region (Bedrock) because the DB proxy lives in the cluster "
            "region. Falls back to the boto3-resolved region "
            "(AWS_DEFAULT_REGION/AWS_REGION) when unset."
        ),
    )
    chat_user_message_offload_tokens: int = Field(
        default=4_000,
        ge=500,
        description="User messages estimated above this many tokens are "
        "offloaded to durable storage and replaced in-context by a pinned "
        "stub (head/tail preview + retrieval reference). Bounds how much "
        "window a single pinned user message can occupy (~2% of a 200K "
        "window at the default). Requires offload storage and an "
        "auto/agentic context manager; otherwise messages stay inline.",
    )
    context_breakdown_trigger_tokens: int = Field(
        default=120_000,
        ge=1,
        description="Log a per-message-type context breakdown once a "
        "transcript's estimated tokens cross this threshold. Below it, "
        "composition logging is skipped so cheap turns stay quiet. Defaults to "
        "~60% of a 200K window — high enough that only runs actually at risk "
        "of degradation are reported.",
    )
    context_breakdown_step_tokens: int = Field(
        default=60_000,
        ge=1,
        description="After the first breakdown, log again each time the "
        "transcript grows by this many estimated tokens, so a ballooning run is "
        "sampled as it grows instead of logging on every model call.",
    )
    context_input_warn_window_fraction: float = Field(
        default=0.9,
        gt=0,
        le=1,
        description="Fraction of the model context window at which a single "
        "oversized turn emits a one-shot WARN before it can trigger the "
        "context-status collapse. Window-size dependent like the breakdown "
        "thresholds above, so a deployment on a different model can retune when "
        "the near-limit warning fires without a code change.",
    )

    aws_region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "ENTMOOT_AWS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region for Bedrock — the single, required source of region for "
            "Entmoot. Reads the ambient AWS_REGION/AWS_DEFAULT_REGION a pod "
            "already carries, with ENTMOOT_AWS_REGION as an explicit override. "
            "There is no default and no None: when no region is provided "
            "anywhere, constructing the config fails rather than guessing one."
        ),
    )
    model_context_window: int = Field(
        default=200_000,
        gt=0,
        description="Context window (input tokens) of the active model. Used by "
        "toolConfig telemetry to express tool-schema cost as a fraction of the "
        "window. In the current single-model paradigm this tracks the deployed "
        "model (Claude Sonnet 4.x = 200K); override per model where it matters.",
    )
    bedrock_max_tokens: int = Field(
        default=64000,
        ge=1,
        description="Maximum tokens in a Bedrock model response. Set to the "
        "model's real output ceiling (Sonnet 4.x = 64K) — a low cap raises "
        "MaxTokensReached mid-turn when the agent writes a long script or "
        "summarizes large tool results in a code-native session.",
    )
    bedrock_max_retries: int = Field(
        default=3,
        ge=0,
        description="Bedrock max retry attempts",
    )
    bedrock_read_timeout: int = Field(
        default=600,
        gt=0,
        description="boto read timeout (seconds) for the Bedrock client. Large "
        "context in a code-native turn pushes time-to-first-token well past the "
        "60s boto default (200s+ observed on complex queries); a short timeout "
        "kills the request mid-generation. Independent of the code-interpreter "
        "sandbox timeout.",
    )
    bedrock_connect_timeout: int = Field(
        default=30,
        gt=0,
        description="boto connect timeout (seconds) for the Bedrock client.",
    )
    catalog_connect_timeout: int = Field(
        default=5,
        gt=0,
        description="Connect timeout (seconds) for model-discovery clients "
        "(boto for Bedrock, httpx for OpenAI-compatible discovery/probe). "
        "Deliberately shorter than the inference client's connect timeout.",
    )
    catalog_read_timeout: int = Field(
        default=15,
        gt=0,
        description="Read timeout (seconds) for model-discovery clients "
        "(boto for Bedrock, httpx for OpenAI-compatible discovery/probe). "
        "Independent of bedrock_read_timeout/openai_read_timeout.",
    )
    catalog_max_attempts: int = Field(
        default=2,
        ge=0,
        description="boto max retry attempts for the model-discovery client. "
        "Low by design — a region that does not answer quickly is skipped "
        "rather than retried, keeping the discovery fan-out bounded.",
    )
    catalog_max_parallel_regions: int = Field(
        default=6,
        ge=1,
        description="Maximum concurrent regional model-catalog requests per "
        "provider. Tune per environment to balance discovery latency against "
        "connection and API pressure.",
    )
    catalog_cache_freshness_seconds: int = Field(
        default=900,
        gt=0,
        description="How long a cached model-discovery snapshot is served before "
        "it is treated as stale and refreshed. Discovery fans out across every "
        "region, so a short window would re-hit the whole fleet too often; "
        "15 minutes balances freshness against discovery cost.",
    )
    catalog_verify_lock_timeout_seconds: float = Field(
        default=2.0,
        gt=0,
        description="How long a successful model probe waits for the catalog "
        "lock to persist its verified tool-use mark. A discovery refresh holds "
        "that lock across its whole fan-out; past this bound the probe returns "
        "its verdict without writing the mark (verification_persisted=false) "
        "instead of holding the admin request open.",
    )
    bedrock_prompt_caching: bool = Field(
        default=True,
        description="Enable Bedrock automatic prompt caching (CacheConfig "
        "strategy='auto') for Claude models. Places a cache point at the end of "
        "the last user message so multi-cycle turns re-read the large stable "
        "prefix (system prompt + SDK catalog + tool defs + prior turns) from "
        "cache instead of reprocessing it — the dominant per-turn latency and "
        "token cost in the code-native agent. Also caches tool definitions. "
        "Server-side at Bedrock (not Valkey); a no-op on non-Claude models.",
    )

    openai_base_url: str = Field(
        default="",
        description="Base URL of an OpenAI-compatible LLM gateway (e.g. a "
        "LiteLLM proxy fronting the environment's sanctioned model). When set, "
        "the openai_compatible provider adapter is active and the agent can "
        "route to it via the platform policy instead of Bedrock. Empty (the "
        "default) leaves the adapter present but discovering no models, so a "
        "Bedrock-only deployment is unchanged. Must be the OpenAI v1 root "
        "(the SDK appends /chat/completions etc.).",
    )
    openai_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Bearer API key for the OpenAI-compatible gateway. Held as "
        "SecretStr and never logged. A gateway that authenticates solely by "
        "mTLS/PKI (see openai_client_cert) may leave this empty; the OpenAI SDK "
        "still requires a non-empty key string, so the adapter sends a "
        "placeholder when this is unset.",
    )
    openai_model_ids: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Explicit model ids the OpenAI-compatible gateway exposes "
        "(e.g. ['gemma-3-27b-it']). When non-empty, discovery advertises "
        "exactly these ids and skips the /models listing — the right posture "
        "for a locally hosted single-model gateway. When empty, discovery calls "
        "the gateway's /models endpoint. Accepts a YAML list (helm values) or a "
        "comma-separated string in ENTMOOT_OPENAI_MODEL_IDS.",
    )
    openai_client_cert: str = Field(
        default="",
        description="Filesystem path to the client certificate (PEM) presented "
        "for mutual-TLS / PKI authentication to the gateway — the NPE identity "
        "the application uses. Empty disables client-cert auth. If the private "
        "key is in a separate file, set openai_client_key too; otherwise the "
        "key is read from this combined PEM.",
    )
    openai_client_key: str = Field(
        default="",
        description="Filesystem path to the client private key (PEM) when it is "
        "stored separately from openai_client_cert. Empty means the key lives "
        "in the certificate file (or client-cert auth is disabled).",
    )
    openai_connect_timeout: float = Field(
        default=10.0,
        gt=0,
        description="Connect timeout (seconds) for the OpenAI-compatible "
        "gateway HTTP client's inference requests. Discovery and the model "
        "probe use the shorter catalog_connect_timeout instead.",
    )
    openai_read_timeout: float = Field(
        default=600.0,
        gt=0,
        description="Read timeout (seconds) for OpenAI-compatible inference. "
        "Mirrors bedrock_read_timeout: a code-native turn's time-to-first-token "
        "can run to several minutes, so a short timeout kills generation.",
    )
    openai_probe_read_timeout: int | None = Field(
        default=None,
        gt=0,
        description="Read timeout (seconds) for OpenAI-compatible "
        "discovery/probe. Defaults to catalog_read_timeout.",
    )
    openai_max_tokens: int = Field(
        default=8192,
        ge=1,
        description="Maximum tokens in an OpenAI-compatible model response. "
        "Sized for smaller self-hosted models (e.g. Gemma) rather than the "
        "64K Bedrock ceiling; raise it for a large-output gateway model.",
    )

    @field_validator("openai_model_ids", mode="before")
    @classmethod
    def _split_openai_model_ids(cls, value: object) -> list[str]:
        """Accept a YAML list or a comma-separated env string (NoDecode field)."""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        raise TypeError(
            "openai_model_ids must be a comma-separated string or a list, "
            f"got {type(value).__name__}"
        )

    pool_max_connections: int = Field(
        default=100,
        ge=1,
        description="HTTP pool max connections",
    )
    pool_max_keepalive: int = Field(
        default=20,
        ge=1,
        description="HTTP pool max keepalive connections",
    )
    pool_timeout: float = Field(
        default=TIMEOUTS.internal_standard,
        gt=0,
        description="HTTP pool default timeout in seconds",
    )
    pool_retry_max_attempts: int = Field(
        default=3,
        ge=1,
        description="Max retries for transient upstream-unavailable responses "
        "(replica draining during consolidation/redeploy). 503 is retried for "
        "any method; 502 only for idempotent methods (see _RetryTransport).",
    )
    pool_retry_base_delay: float = Field(
        default=1.0,
        gt=0,
        description="Base seconds for linear backoff between pool retries.",
    )
    # Entmoot→Xylem HTTP timeout for tool invocation. Must exceed the
    # Xylem-side ``mcp_invocation_timeout`` (default 300s in heartwood,
    tool_invocation_timeout: float = Field(
        default=DEFAULT_TOOL_INVOCATION_TIMEOUT,
        gt=0,
        description="Entmoot→Xylem HTTP timeout for tool invocation (seconds). "
        "Must exceed Xylem's mcp_invocation_timeout so the gateway's "
        "own timeout fires first on slow tools.",
    )
    execution_timeout: float = Field(
        default=TIMEOUTS.agent_execution - 60,
        gt=0,
        description="Graceful execution timeout in seconds. "
        "Executor emits ErrorEvent before worker kills the task.",
    )
    worker_job_timeout: float = Field(
        default=TIMEOUTS.agent_execution,
        gt=0,
        description="Hard ceiling per worker job in seconds. "
        "Must be greater than execution_timeout.",
    )
    worker_concurrency: int = Field(
        default=8,
        ge=1,
        le=50,
        description="Max concurrent jobs per worker replica. "
        "Higher values improve throughput when jobs are LLM-bound. "
        "The worker's DB pool is sized from this (see db_worker_pool_size).",
    )
    schedule_suspend_threshold: int = Field(
        default=3,
        ge=1,
        description="Consecutive failed scheduled runs (K) after which the worker "
        "auto-suspends a script's schedule. A stale plan pointing at a "
        "renamed/removed tool fails every fire; this stops it re-running forever. "
        "Counting CONSECUTIVE failures with a reset on any success is what keeps a "
        "single transient blip from suspending a healthy plan.",
    )

    chat_context_manager: Literal["agentic", "auto"] = Field(
        default="agentic",
        description="Chat context-management strategy. Locked to a validated set "
        "(Literal) so an unknown value fails fast at startup rather than reaching "
        "Agent(). Both values hand off to Strands' composed "
        "SummarizingConversationManager + ContextOffloader; they differ only in "
        "how aggressively oversized tool results are offloaded. Default 'agentic' "
        "won a live 4-way A/B on a heavy spatial-analytics conversation: "
        "cumulative cache-read (a proxy for retained context) was ~158K vs ~1.8M "
        "for 'auto' — ~11x less context accumulation at comparable latency and "
        "faithful recall, because it offloads large tool results aggressively "
        "(model-driven, no eager proactive compression). 'auto' = summarize + "
        "offload with proactive compression.",
    )
    sandbox_timeout_ms: int = Field(
        default=int(TIMEOUTS.internal_standard * 1000),
        ge=1000,
        le=3600000,
        description=(
            "Sandbox code execution timeout in milliseconds. "
            "Conservative default (30s) for webserver safety. "
            "Worker deployments should override via ENTMOOT_SANDBOX_TIMEOUT_MS "
            "(e.g. 600000 for 10 min)."
        ),
    )
    chat_effect_tool_timeout: float = Field(
        default=300.0,
        gt=0,
        description=(
            "Per-call timeout (seconds) for slow chat tools whose server-side work "
            "legitimately takes minutes — notably spatial analytics (build_kde, "
            "detect_route_deviations, …). Applied as the SDK sandbox invoker's "
            "per-call budget so the tight data-tool ``tool_timeout`` (120s) does "
            "not truncate a valid long-running call."
        ),
    )
    chat_sandbox_sdk_scopes: list[str] = Field(
        default_factory=lambda: [
            "workspace",
            "data",
            "capabilities",
            "analytics",
            "geo",
            "spatial",
            "scripts",
            "artifacts",
            "automl",
            "builds",
            "ui",
            "documents",
            "alerts",
            "tools",
        ],
        description=(
            "SDK namespace scopes available inside the chat sandbox. Both the lead "
            "chat agent and any spawned workers select from this whitelist. "
            "External data sources are discovered as introspectable objects under "
            "``data.sources`` (``dir(data.sources)`` / ``help(data.sources.<name>)``), "
            "and trained ML capabilities under ``capabilities`` "
            "(``dir(capabilities)`` / ``help(capabilities.<name>)``) — both by "
            "introspection over the real set, not by keyword-searching a registry, "
            "so ``catalog`` is intentionally absent from chat. ``ui`` controls "
            "the browser from exact workspace handles and is lead-only; spawned "
            "workers do not receive it. ``tools.call`` "
            "remains as an escape hatch for a tool whose qualified name the agent "
            "already holds. ``alerts`` is present so an author can preview a "
            "monitor declaration (``alerts.alarm(...)``) while building a script; "
            "with no saved script bound it previews and persists nothing, then "
            "records for real once the code runs as a saved script. Chat does not "
            "train models itself, so ``ml`` is absent and the training and serving "
            "tools are denied. ``builds`` lets the lead follow and cancel the "
            "conversation's capability build, and is lead-only. ``automl`` also "
            "submits one, so it reaches only the model-builder worker the lead "
            "spawns, never the lead itself. Both back the ``automl`` and "
            "``model-building`` skills, which keep them out of the always-on "
            "prompt catalogue (see the executor's skill-scoped set)."
        ),
    )
    automl_train_timeout_s: float = Field(
        default=1200.0,
        ge=60.0,
        description="How long a capability build waits for its training Job "
        "before cancelling it and failing the build.",
    )
    automl_deploy_timeout_s: float = Field(
        default=300.0,
        ge=30.0,
        description="How long a capability build waits for its serving endpoint "
        "to become ready before failing the build.",
    )
    chat_sandbox_timeout_ms: int = Field(
        default=360_000,
        ge=1_000,
        le=3_600_000,
        description="Sandbox per-execute_python-call timeout for chat (ms). Must "
        "be >= chat_effect_tool_timeout (a slow SDK tool call such as a spatial "
        "analytics build runs inside one execute_python step); the startup "
        "validator enforces this. Default 360s gives the 300s effect-tool budget "
        "headroom for surrounding sandbox work in the same step.",
    )
    chat_worker_sandbox_timeout_ms: int = Field(
        default=600_000,
        ge=1_000,
        le=3_600_000,
        description=(
            "Sandbox per-execute_python-call timeout for spawned chat workers (ms). "
            "Higher than the lead's because workers do the heavy lifting of a turn."
        ),
    )
    # ui.snapshot() round trip. The browser waits up to 5s for the map to
    # settle (SNAPSHOT_SETTLE_TIMEOUT_MS in packages/ui/app/lib/map/
    # map-snapshot.ts, pinned below the grace by a test), then posts. The
    # startup validator keeps grace < wait < ttl and the wait inside one
    # execute_python step.
    map_snapshot_wait_s: float = Field(
        default=10.0,
        gt=0,
        le=60.0,
        description="How long ui.snapshot() waits for the browser's reply before "
        "telling the agent no browser answered. Paid in full only when nobody "
        "answers (the tab was closed mid-turn).",
    )
    map_snapshot_error_grace_s: float = Field(
        default=6.0,
        gt=0,
        description="How long an error reply (e.g. 'No map is open' from a tab "
        "without a map) is held back in case another tab of the same chat posts "
        "an image. Must exceed the browser's settle wait plus the upload.",
    )
    map_state_wait_s: float = Field(
        default=10.0,
        gt=0,
        le=60.0,
        description="Longest ui.state() waits for the browser to apply the turn's "
        "UI actions and finish loading layers. Long enough for a fit animation "
        "and a layer's data load; a closed tab costs the turn this much. At most "
        "60s, which the sandbox bridge timeout (MAP_STATE_INVOKE_TIMEOUT) covers.",
    )
    map_snapshot_ttl_s: int = Field(
        default=120,
        ge=10,
        description="Lifetime of a stored snapshot reply in Valkey; outlives any "
        "wait so a late reply is dropped rather than kept.",
    )
    chat_max_spawn_rounds: int = Field(
        default=3,
        ge=1,
        le=20,
        description="Hard cap on spawn() calls per chat response (backstop).",
    )
    chat_max_total_workers: int = Field(
        default=6,
        ge=1,
        le=50,
        description="Hard cap on total worker subagents spawned per chat response.",
    )
    chat_tool_error_max_tools: int = Field(
        default=10,
        ge=1,
        le=100,
        description="Max distinct tool names kept in a terminal event's tool-error "
        "summary, bounding a turn with many failed calls.",
    )
    chat_tool_error_detail_max_chars: int = Field(
        default=500,
        ge=1,
        description="Max characters of the first tool error kept in a terminal "
        "event's tool-error summary, so one big error cannot bloat the record.",
    )
    # Cross-turn persistence of the chat code-interpreter namespace. The
    # lead agent's user-defined variables/handles are serialised to Valkey and
    # rehydrated on the next turn of the same session — by ANY worker replica —
    # instead of being rebuilt each turn. A miss (expired, unserialisable,
    # Valkey down) cleanly falls back to rebuilding, so there is no correctness
    # risk, only a lost optimisation.
    chat_persist_session_namespace: bool = Field(
        default=True,
        description=(
            "Persist the lead chat agent's execute_python variables across turns "
            "of the same session (durable, Valkey-backed, cross-replica). When "
            "off, every turn starts from an empty namespace (prior behaviour)."
        ),
    )
    chat_session_namespace_ttl_s: float = Field(
        default=3600.0,
        ge=1.0,
        description=(
            "Time-to-live (seconds) for a session's persisted sandbox namespace, "
            "refreshed on every turn. A session idle longer than this expires and "
            "its next turn rebuilds. Default 1h matches a typical analyst session "
            "and caps stale retention in Valkey."
        ),
    )
    chat_session_namespace_max_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=1024,
        description=(
            "Size cap (bytes) on a session's serialised sandbox namespace. Over "
            "the cap, the largest variables are left out until the rest fits, "
            "and the next turn's prompt names them for rebuild, so a session "
            "accreting bulk data doesn't bloat Valkey or stall the worker "
            "serialising it. Default 8 MiB; bulk data belongs in "
            "S3/catalog, not the carried notebook."
        ),
    )
    # Sandbox thrash guards. Calls made inside execute_python don't count against
    # max_iterations, so these are what bound a stuck agent before the execution
    # timeout.
    sandbox_max_identical_calls: int = Field(
        default=3,
        ge=2,
        le=50,
        description=(
            "Max times one (tool, arguments) pair may be invoked from the sandbox "
            "within a single execution before the invoker refuses it. Catches the "
            "identical-arg retry loop; the refusal names the repeat so the "
            "model changes approach rather than re-issuing the same call."
        ),
    )
    sandbox_max_total_calls: int = Field(
        default=400,
        ge=10,
        le=2000,
        description=(
            "Runaway backstop on total SDK tool calls from the sandbox within one "
            "execution, independent of max_iterations (which doesn't count "
            "in-sandbox calls). Exceeding it refuses the call and hard-stops the "
            "run. Deliberately set far above any working limit: a cap on CALLS is "
            "only a proxy for what actually breaks a turn — filling the context "
            "window — and the proxy misfires on productive work, so tuning it down "
            "truncates long-but-progressing analyses. The primary defence is the "
            "identical-call guard (a repeat with identical arguments cannot yield "
            "anything new); context pressure is measured "
            "(ToolConfigSizeHook.context_pressure) but not yet consumed as a stop, "
            "so this ceiling is the only bound on a pathological loop that "
            "produces no context growth."
        ),
    )
    # Platform tool rate limits. These are the ceilings a tool and a server carry
    # until a platform admin stores their own; the admin API reports them as
    # ``rate_limit_defaults``. Per MINUTE and per USER, shared across all of that
    # user's chats, scheduled scripts and spawned workers — unlike
    # sandbox_max_total_calls, which is per execution. The same doctrine applies
    # (see above): a cap on calls misfires on productive work, so these sit far
    # above what a working loop needs and are a backstop, not a budget.
    tool_rate_limit_default_per_minute: int = Field(
        default=400,
        ge=1,
        le=10_000_000,
        description=(
            "Calls per minute one user may make to a single tool, where an admin "
            "has stored no limit for it. Deliberately generous: a saved script "
            "that loops over a few hundred features through one tool must not fail "
            "mid-run with nobody watching to raise the limit."
        ),
    )
    server_rate_limit_default_per_minute: int = Field(
        default=100_000,
        ge=1,
        le=10_000_000,
        description=(
            "Calls per minute one user may make across one server's tools, where "
            "an admin has stored no limit for it. Sits at the global ceiling so it "
            "only binds once an admin lowers it or the global one is raised."
        ),
    )
    sandbox_replay_max_bytes: int = Field(
        default=64 * 1024,
        ge=1024,
        le=1024 * 1024,
        description="Size ceiling (bytes) on a single tool result the "
        "identical-call guard caches to replay in place of a refusal. A larger "
        "result falls back to the plain refusal so the cache never holds a heavy "
        "payload.",
    )
    sandbox_replay_cache_max_bytes: int = Field(
        default=4 * 1024 * 1024,
        ge=64 * 1024,
        le=64 * 1024 * 1024,
        description="Total size ceiling (bytes) on one execution's replay cache, "
        "across every entry. Bounds what the per-result ceiling alone cannot: "
        "entry count otherwise grows with sandbox_max_total_calls, and every "
        "spawned worker holds its own cache. Least-recently-replayed entries are "
        "evicted to stay inside it.",
    )

    # Sandbox SDK surface. These shape what the agent SEES when a call goes
    # wrong, so they are settings rather than constants: a knob invisible until
    # you grep the module it lives in cannot be tuned or reasoned about.
    #
    # The invoker settings among these reach chat and saved-script runs alike,
    # through SandboxFactory.knobs_from. The catalogue budget reaches the chat
    # prompt renderer only: a saved script has no prompt.
    sandbox_max_replays_per_signature: int = Field(
        default=2,
        ge=1,
        le=50,
        description="Times one (tool, arguments) signature may be served from the "
        "replay cache before the identical guard goes back to refusing it. A "
        "replay returns a whole result plus a notice, so an agent that keeps "
        "asking adds MORE context per iteration than a refusal does — this is "
        "what ends a replay loop, rather than leaving it to the far-off "
        "sandbox_max_total_calls ceiling.",
    )
    sandbox_catalog_description_max_chars: int = Field(
        default=480,
        ge=120,
        le=4000,
        description="Per-verb budget for the SDK catalogue, which rides in the "
        "system prompt on EVERY model call — so it is paid once per verb per "
        "call, not once. Reaches the chat lead and the workers it spawns. The "
        "SEADS agent factory, a skill's appended scope catalogue and in-sandbox "
        "help() build from the same renderer at its default: they hold no "
        "config, and help() is the full-text escape hatch the budget exists to "
        "defer to. Truncation stops on a paragraph boundary; a verb whose "
        "docstring states a contract the agent must satisfy opts out "
        "(catalog_full).",
    )
    sdk_tool_name_hint_max_matches: int = Field(
        default=5,
        ge=1,
        le=25,
        description="Registered qualified names listed when a call used a wrong "
        "tool name, so the agent can correct it instead of retrying the same "
        "malformed shape.",
    )
    sdk_repeat_effect_notice_floor: int = Field(
        default=2,
        ge=2,
        le=50,
        description="Earliest identical re-run of a side-effecting verb that may "
        "carry the repeat-effect notice, so the notice never fires on a verb's "
        "first run. The effective threshold is the greater of this and "
        "sandbox_max_identical_calls.",
    )

    chat_max_parallel_workers: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Max chat worker subagents running concurrently.",
    )
    chat_worker_summary_tail: int = Field(
        default=4000,
        ge=500,
        le=50000,
        description=(
            "Trim each chat worker's summary handed back to the lead to this many "
            "trailing chars; protects the lead's context window from chatty workers."
        ),
    )
    chat_worker_max_handed_back_datasets: int = Field(
        default=10,
        ge=1,
        le=100,
        description=(
            "Most datasets one spawned worker hands back to the lead, newest kept; "
            "the rest are counted, not listed. Each costs the lead a schema summary "
            "in context, and an exploring worker can persist dozens."
        ),
    )

    valkey_url: str = Field(
        default="redis://fangorn-data-valkey:6379",
        description="Valkey connection URL for execution coordination",
    )
    valkey_prefix: str = Field(
        default="entmoot:",
        description="Key prefix for Valkey entries",
    )
    valkey_pool_size: int = Field(
        default=200,
        ge=1,
        description="Valkey connection pool size. Must accommodate concurrent "
        "pubsub subscriptions (one per SSE stream) plus regular operations.",
    )
    valkey_socket_timeout: float = Field(
        default=30.0,
        gt=0,
        description="Socket timeout for Valkey request/response operations. "
        "Pubsub subscribers use None (no timeout) since they wait "
        "indefinitely for events between heartbeats.",
    )

    @property
    def worker_db_pool_size(self) -> int:
        """The worker pool's max size: explicit, else derived from concurrency."""
        if self.db_worker_pool_size is not None:
            return self.db_worker_pool_size
        return (
            self.worker_concurrency * WORKER_DB_CONNECTIONS_PER_JOB
            + WORKER_DB_POOL_HEADROOM
        )

    @model_validator(mode="after")
    def _pool_min_within_max(self) -> Self:
        if self.db_pool_min_size > self.db_pool_size:
            raise ValueError(
                f"db_pool_min_size ({self.db_pool_min_size}) exceeds "
                f"db_pool_size ({self.db_pool_size})"
            )
        if self.db_pool_min_size > self.worker_db_pool_size:
            raise ValueError(
                f"db_pool_min_size ({self.db_pool_min_size}) exceeds the worker "
                f"pool size ({self.worker_db_pool_size})"
            )
        return self

    @model_validator(mode="after")
    def _worker_pool_covers_concurrency(self) -> Self:
        floor = self.worker_concurrency + WORKER_DB_POOL_HEADROOM
        if self.db_worker_pool_size is not None and self.db_worker_pool_size < floor:
            raise ValueError(
                f"db_worker_pool_size ({self.db_worker_pool_size}) is below "
                f"worker_concurrency ({self.worker_concurrency}) + "
                f"{WORKER_DB_POOL_HEADROOM}: running jobs would queue on "
                f"pool.acquire() with no timeout"
            )
        return self

    @model_validator(mode="after")
    def _replay_cache_holds_at_least_one_result(self) -> Self:
        if self.sandbox_replay_max_bytes > self.sandbox_replay_cache_max_bytes:
            msg = (
                f"sandbox_replay_max_bytes ({self.sandbox_replay_max_bytes}) must "
                f"not exceed sandbox_replay_cache_max_bytes "
                f"({self.sandbox_replay_cache_max_bytes}): a result allowed to be "
                f"larger than the whole cache would be admitted after evicting "
                f"every other entry, leaving the total budget unenforced."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _map_snapshot_timings_nest(self) -> Self:
        # grace < wait: an error reply must be able to reach the waiting call.
        # wait < ttl: the reply must still be stored when the wait reads it.
        # wait < step: the call runs inside one execute_python step.
        step_s = self.chat_sandbox_timeout_ms / 1000
        nested = (
            self.map_snapshot_error_grace_s
            < self.map_snapshot_wait_s
            < self.map_snapshot_ttl_s
        )
        if not nested or self.map_snapshot_wait_s >= step_s:
            msg = (
                "Map snapshot timings must nest: map_snapshot_error_grace_s "
                f"({self.map_snapshot_error_grace_s}s) < map_snapshot_wait_s "
                f"({self.map_snapshot_wait_s}s) < map_snapshot_ttl_s "
                f"({self.map_snapshot_ttl_s}s), and the wait below "
                f"chat_sandbox_timeout_ms ({step_s}s)."
            )
            raise ValueError(msg)
        if self.map_state_wait_s >= step_s:
            msg = (
                f"map_state_wait_s ({self.map_state_wait_s}s) must be below "
                f"chat_sandbox_timeout_ms ({step_s}s): ui.state() runs inside one "
                "execute_python step."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _execution_timeout_below_job_timeout(self) -> Self:
        if self.execution_timeout >= self.worker_job_timeout:
            msg = (
                f"execution_timeout ({self.execution_timeout}s) must be less than "
                f"worker_job_timeout ({self.worker_job_timeout}s) so executors can "
                f"emit a clean ErrorEvent before the worker kills the task."
            )
            raise ValueError(msg)
        # Sandbox nesting invariant (inner < outer, same rule as TimeoutTiers).
        # A single SDK tool call (chat_effect_tool_timeout — e.g. a multi-minute
        # spatial-analytics build) runs INSIDE one execute_python step, whose
        # wall-clock is bounded by chat_sandbox_timeout_ms. If the per-call
        # budget exceeds the step budget,
        # the enclosing sandbox kills a valid long tool call before its own
        # timeout fires — a silent truncation, not a structured error. Fail fast
        # at startup instead.
        chat_sandbox_timeout_s = self.chat_sandbox_timeout_ms / 1000
        if self.chat_effect_tool_timeout > chat_sandbox_timeout_s:
            msg = (
                f"chat_effect_tool_timeout ({self.chat_effect_tool_timeout}s) must "
                f"not exceed chat_sandbox_timeout_ms "
                f"({chat_sandbox_timeout_s}s): a slow SDK tool call (e.g. a "
                f"spatial-analytics build) runs inside one execute_python step, so the "
                f"per-call budget must fit within the step budget or the sandbox "
                f"truncates it before a structured timeout can surface. Raise "
                f"ENTMOOT_CHAT_SANDBOX_TIMEOUT_MS (or lower "
                f"ENTMOOT_CHAT_EFFECT_TOOL_TIMEOUT)."
            )
            raise ValueError(msg)
        return self

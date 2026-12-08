"""Shared configuration for the Fangorn eval harness.

Single source of truth for model registry, execution modes, paths, and defaults.
Uses BaseLoadableSettings for proper env var handling.
"""

from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.base import BaseLoadableSettings

# ── Static paths (not env-configurable) ─────────────────────────────────

DATASETS_DIR = Path(__file__).parents[1] / "datasets"
BASELINES_DIR = Path(__file__).parent / "baselines"

# ── Execution Modes ──────────────────────────────────────────────────────

# Mirrors entmoot's ExecutionMode enum (chat/script). Submitting anything else
# yields an invalid execution_mode, so keep this in lockstep with the enum.
EXECUTION_MODES = ["chat", "script"]


# ── Settings ─────────────────────────────────────────────────────────────


class EvalConfig(BaseLoadableSettings):
    """Eval harness configuration.

    Environment Variables:
        FANGORN_EVAL_DIR: Local results directory
        FANGORN_GATEWAY_URL: Gateway URL for live mode
        FANGORN_ENTMOOT_URL: Direct entmoot URL (in-cluster)
        FANGORN_XYLEM_URL: Direct xylem URL for fixture seeding
        FANGORN_WORKSPACE_ID: Workspace for live executions
        FANGORN_AGENT_ID: Agent to invoke for live executions (default chat)
        FANGORN_EVAL_POLL_TIMEOUT: Poll deadline in seconds for one live execution
        FANGORN_EVAL_CONCURRENCY: Scenario-runs in flight at once in live mode
        FANGORN_EVAL_EXPORT_S3: S3 URI for the durable run export (empty: off)
        FANGORN_EVAL_GIT_SHA / CI_COMMIT_SHA: Commit stamped on exported runs
        FANGORN_EVAL_GIT_BRANCH / CI_COMMIT_REF_NAME: Branch stamped on exports
        FANGORN_EVAL_PIPELINE_ID / CI_PIPELINE_ID: Pipeline stamped on exports
        FANGORN_COGNITO_DOMAIN: Cognito domain for auth
        FANGORN_COGNITO_CLIENT_ID: Cognito machine client ID
        FANGORN_COGNITO_CLIENT_SECRET: Cognito machine client secret
        FANGORN_EVAL_MLFLOW: Enable MLflow logging
        MLFLOW_TRACKING_URI: MLflow server URL
        KEYCLOAK_URL: Keycloak URL for local k3s auth
        KEYCLOAK_USERNAME: Keycloak username (local dev)
        KEYCLOAK_PASSWORD: Keycloak password (local dev)
        KEYCLOAK_CLIENT_SECRET: Keycloak confidential-client secret (local dev)
    """

    model_config = SettingsConfigDict(
        env_prefix="FANGORN_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    eval_dir: Path = Field(
        default_factory=lambda: Path.home() / ".fangorn-eval",
        description="Local results storage directory",
    )
    gateway_url: str = Field(
        default="http://localhost:3000",
        description="Gateway URL for live mode",
    )
    entmoot_url: str = Field(
        default="",
        description="Direct entmoot URL (overrides gateway_url/entmoot)",
    )
    xylem_url: str = Field(
        default="",
        description="Direct xylem URL for fixture seeding (e.g. http://fangorn-xylem:8000)",
    )
    workspace_id: str = Field(
        default="",
        description="Workspace ID for live executions",
    )
    agent_id: str = Field(
        default="chat",
        description="Agent ID to invoke for live executions",
    )
    eval_poll_timeout: float = Field(
        default=1740.0,
        gt=0,
        description=(
            "Poll deadline in seconds for one live execution. The default matches "
            "entmoot's execution_timeout so a slow-but-successful run is graded "
            "on its final answer; a lower value fails a slow or hung scenario "
            "fast, recording it as a timeout failure."
        ),
    )
    eval_concurrency: int = Field(
        default=1,
        ge=1,
        description="Scenario-runs in flight at once in live mode",
    )
    eval_export_s3: str = Field(
        default="",
        description="S3 URI for the durable run export; empty disables it",
    )
    # The in-cluster eval Job has no CI_* variables, so it sets FANGORN_EVAL_*.
    eval_git_sha: str = Field(
        default="",
        validation_alias=AliasChoices("FANGORN_EVAL_GIT_SHA", "CI_COMMIT_SHA"),
        description="Commit stamped on exported runs",
    )
    eval_git_branch: str = Field(
        default="",
        validation_alias=AliasChoices("FANGORN_EVAL_GIT_BRANCH", "CI_COMMIT_REF_NAME"),
        description="Branch stamped on exported runs",
    )
    eval_pipeline_id: str = Field(
        default="",
        validation_alias=AliasChoices("FANGORN_EVAL_PIPELINE_ID", "CI_PIPELINE_ID"),
        description="CI pipeline stamped on exported runs",
    )
    cognito_domain: str = Field(
        default="",
        description="Cognito domain for OAuth token",
    )
    cognito_client_id: str = Field(
        default="",
        description="Cognito machine client ID",
    )
    cognito_client_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Cognito machine client secret",
    )
    cognito_scope: str = Field(
        default="fangorn-api/read fangorn-api/write",
        description=(
            "OAuth scope requested for the Cognito client_credentials grant. "
            "Must match the app client's scopes in auth-stack.ts (the analyst "
            "client is read+write); scoped clients reject an unscoped request."
        ),
    )
    eval_mlflow: bool = Field(
        default=False,
        description="Enable MLflow logging",
    )
    mlflow_tracking_uri: str = Field(
        default="http://localhost:5000",
        alias="MLFLOW_TRACKING_URI",
        description="MLflow tracking server URL",
    )
    keycloak_url: str = Field(
        default="http://localhost:8080",
        description="Keycloak URL for local dev auth",
    )
    keycloak_username: str = Field(
        default="analyst",
        description="Keycloak username (local dev only)",
    )
    keycloak_password: str = Field(
        default="analyst",
        description="Keycloak password (local dev only)",
    )
    keycloak_client_secret: SecretStr = Field(
        default=SecretStr("fangorn-ui-secret"),
        description="Keycloak confidential-client secret for fangorn-ui (local dev)",
    )


# ── Model Registry ───────────────────────────────────────────────────────

MODEL_REGISTRY: dict[str, dict[str, str]] = {
    "sonnet-4.5": {
        "model_id": "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        "label": "Claude Sonnet 4.5",
        "family": "claude",
    },
    "sonnet-4.6": {
        "model_id": "us.anthropic.claude-sonnet-4-6",
        "label": "Claude Sonnet 4.6",
        "family": "claude",
    },
    "sonnet-5.5": {
        "model_id": "us.anthropic.claude-sonnet-5-5",
        "label": "Claude Sonnet 5.5",
        "family": "claude",
    },
    "opus-4.5": {
        "model_id": "us.anthropic.claude-opus-4-5-20251101-v1:0",
        "label": "Claude Opus 4.5",
        "family": "claude",
    },
    "opus-4.6": {
        "model_id": "us.anthropic.claude-opus-4-6-v1",
        "label": "Claude Opus 4.6",
        "family": "claude",
    },
    "nova-pro": {
        "model_id": "amazon.nova-pro-v1:0",
        "label": "Amazon Nova Pro",
        "family": "nova",
    },
    "nova-2lite": {
        "model_id": "us.amazon.nova-2-lite-v1:0",
        "label": "Amazon Nova 2 Lite",
        "family": "nova",
    },
    "openai-oss-120b": {
        "model_id": "openai.gpt-oss-120b-1:0",
        "label": "OpenAI OSS 120B",
        "family": "oai",
    },
}

MODEL_ALIASES: dict[str, str] = {
    "sonnet": "sonnet-5.5",
    "opus": "opus-4.6",
    "nova": "nova-pro",
}

# ── Token Pricing (per 1K tokens) ───────────────────────────────────────


def _price(input_per_1k: float, output_per_1k: float) -> dict[str, float]:
    """Per-1K prices, with Anthropic's prompt-cache rates derived from input.

    Cache reads bill at 0.1x and cache writes (5-minute TTL) at 1.25x the input
    rate. ``input`` prices only the uncached part of the prompt; providers
    report the cache tiers as separate counts (see token_usage.py).
    """
    return {
        "input": input_per_1k,
        "output": output_per_1k,
        "cache_read": round(input_per_1k * 0.1, 8),
        "cache_write": round(input_per_1k * 1.25, 8),
    }


TOKEN_PRICING: dict[str, dict[str, float]] = {
    "sonnet-4.5": _price(0.003, 0.015),
    "sonnet-4.6": _price(0.003, 0.015),
    "sonnet-5.5": _price(0.002, 0.010),
    "opus-4.5": _price(0.005, 0.025),
    "opus-4.6": _price(0.005, 0.025),
    "nova-pro": _price(0.0008, 0.0032),
    "nova-2lite": _price(0.0006, 0.0024),
    "openai-oss-120b": _price(0.003, 0.012),
    "default": _price(0.003, 0.015),
}


def resolve_model_id(name: str) -> tuple[str, str]:
    """Resolve a model name to (canonical_name, bedrock_model_id).

    Accepts registry names, aliases, or raw Bedrock model IDs.

    Returns:
        Tuple of (canonical_name, bedrock_model_id).

    Raises:
        ValueError: If name is not found.
    """
    canonical = MODEL_ALIASES.get(name, name)

    if canonical in MODEL_REGISTRY:
        return canonical, MODEL_REGISTRY[canonical]["model_id"]

    if "." in name or ":" in name:
        return name, name

    available = sorted(set(list(MODEL_REGISTRY.keys()) + list(MODEL_ALIASES.keys())))
    raise ValueError(f"Unknown model: '{name}'. Available: {', '.join(available)}")


def get_pricing(model_name: str) -> dict[str, float]:
    """Get token pricing for a model."""
    canonical = MODEL_ALIASES.get(model_name, model_name)
    return TOKEN_PRICING.get(canonical, TOKEN_PRICING["default"])

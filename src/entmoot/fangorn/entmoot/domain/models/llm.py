"""Platform LLM routing, discovery, and audit models."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, TypeAlias, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TOOL_CAPABILITY_UNVERIFIED = (
    "Run a model test to verify the tool-use capability required by Entmoot"
)
TOOL_CAPABILITY_UNSUPPORTED = (
    "Provider metadata reports no tool-use capability required by Entmoot"
)


class LLMProvider(StrEnum):
    """LLM provider adapters supported by Entmoot."""

    BEDROCK_RUNTIME = "bedrock_runtime"
    BEDROCK_MANTLE = "bedrock_mantle"
    OPENAI_COMPATIBLE = "openai_compatible"


# Synthetic ``ModelRef.region`` for providers with no AWS-region concept (an
# OpenAI-compatible gateway, a LiteLLM proxy).
OPENAI_COMPATIBLE_REGION = "openai-compatible"

# ``ModelRef.region`` / ``ModelIdPolicyRule.region`` accept an AWS region or the
# non-AWS sentinel above. Kept as one expression so both fields validate the
# same universe of regions.
_REGION_PATTERN = r"^(?:[a-z]{2}(?:-gov)?-[a-z0-9-]+-\d+|openai-compatible)$"


class ModelRoutingScope(StrEnum):
    """AWS routing boundary used when a model is invoked."""

    REGIONAL = "regional"
    CRIS = "cris"
    APPLICATION_PROFILE = "application_profile"


class ModelPolicyAction(StrEnum):
    """Platform governance decision for a model invocation."""

    ALLOW = "allow"
    DENY = "deny"


class ModelRef(BaseModel):
    """Stable, provider-qualified model identity."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: LLMProvider
    model_id: str = Field(min_length=1)
    region: str = Field(
        min_length=1,
        pattern=_REGION_PATTERN,
    )
    project_id: str | None = None
    routing_scope: ModelRoutingScope = ModelRoutingScope.REGIONAL
    geography: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9-]+$",
    )
    # Provider-set invocation surface for a multi-surface provider (Bedrock
    # Mantle). Excluded from ``key``: not identity, so it never affects dedup,
    # governance, or matching an operator ref to its discovered counterpart. The
    # closed value set is the owning adapter's (``MantleApiSurface``); kept a
    # neutral pattern-checked ``str`` here so the domain owns no provider concept.
    api_surface: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*$")

    @property
    def key(self) -> str:
        """Canonical identity used for de-duplication and cache lookup."""
        return "|".join((
            self.provider.value,
            self.region,
            self.project_id or "",
            self.model_id,
        ))

    @model_validator(mode="after")
    def _validate_provider_region(self) -> "ModelRef":
        """Pair the provider with the region universe it actually uses.

        ``_REGION_PATTERN`` admits both an AWS region and the
        ``openai-compatible`` sentinel, but the two are not interchangeable:
        the sentinel is the OpenAI-compatible provider's only region, and a
        Bedrock provider never carries it. Without this, a cross-product ref
        (e.g. ``bedrock_runtime`` + ``openai-compatible``) validates and
        persists, then fails every execution with ``ModelNotDiscoveredError``
        since no discovered model carries that impossible pair.

        Raises:
            ValueError: If the provider and region belong to different
                universes.
        """
        is_openai = self.provider is LLMProvider.OPENAI_COMPATIBLE
        is_sentinel = self.region == OPENAI_COMPATIBLE_REGION
        if is_openai and not is_sentinel:
            raise ValueError(
                f"provider {self.provider.value!r} requires region "
                f"{OPENAI_COMPATIBLE_REGION!r}, got {self.region!r}"
            )
        if is_sentinel and not is_openai:
            raise ValueError(
                f"region {OPENAI_COMPATIBLE_REGION!r} is only valid for provider "
                f"{LLMProvider.OPENAI_COMPATIBLE.value!r}, not {self.provider.value!r}"
            )
        return self


class OpenAIGatewayConfig(BaseModel):
    """Admin-configured OpenAI-compatible gateway identity.

    Stored on ``LLMSettings`` so an administrator can point the
    ``openai_compatible`` provider at an environment's gateway (e.g. a LiteLLM
    proxy) through ``PUT /admin/llm/settings``, instead of a value baked into
    pod env at deploy time. Carries only the gateway's public identity.

    Deliberately excludes credentials: the bearer API key and mTLS client
    cert/key stay ``EntmootConfig`` fields (env/mounted secret paths), since
    this policy document is admin-readable and its audit history is verbatim.

    Nothing checks this gateway's auth posture at write time, unlike the
    env-config path: ``PUT /admin/llm/settings`` validates governance and the
    model chain, not whether ``base_url`` has a key or cert behind it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str = Field(
        min_length=1,
        description="OpenAI v1 root of the gateway (the SDK appends "
        "/chat/completions etc.), e.g. a LiteLLM proxy.",
    )
    model_ids: list[str] = Field(
        default_factory=list,
        description="Explicit model ids the gateway exposes. Empty defers to "
        "the gateway's /models listing.",
    )


@runtime_checkable
class IModelRoutingSession(Protocol):
    """Mutable execution-scoped route state shared across agent turns."""

    candidates: list[ModelRef]
    attempted: list[ModelRef]
    bound_ref: ModelRef | None


ModelSelector: TypeAlias = ModelRef | IModelRoutingSession | str


class ModelIdPolicyRule(BaseModel):
    """One ordered, first-match model-ID governance contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_id_pattern: str = Field(min_length=1, max_length=512)
    action: ModelPolicyAction
    provider: LLMProvider | None = None
    routing_scope: ModelRoutingScope | None = None
    geography: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")
    region: str | None = Field(
        default=None,
        pattern=_REGION_PATTERN,
    )

    @field_validator("model_id_pattern")
    @classmethod
    def _validate_pattern(cls, value: str) -> str:
        allowed = frozenset(
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/?*-"
        )
        if any(character not in allowed for character in value):
            raise ValueError(
                "model_id_pattern supports AWS model-ID characters plus * and ?"
            )
        return value

    @property
    def selector(self) -> tuple[str, ...]:
        """Stable selector identity used to reject ambiguous duplicates."""
        return (
            self.model_id_pattern,
            self.provider.value if self.provider else "",
            self.routing_scope.value if self.routing_scope else "",
            self.geography or "",
            self.region or "",
        )

    def describe(self) -> str:
        """Render the rule the way an operator wrote it.

        The joined ``selector`` is a positional identity with empty slots for
        unset qualifiers (``us.meta.*||||``), which is unreadable in a message.
        This mirrors the UI's ``describeRule``: the pattern, then only the
        qualifiers that are set.

        Returns:
            ``pattern`` or ``pattern [qualifier, ...]``.
        """
        qualifiers: list[str] = []
        if self.provider is not None:
            qualifiers.append(self.provider.value)
        if self.routing_scope is not None:
            qualifiers.append(self.routing_scope.value)
        if self.geography is not None:
            qualifiers.append(self.geography)
        if self.region is not None:
            qualifiers.append(self.region)
        if not qualifiers:
            return self.model_id_pattern
        return f"{self.model_id_pattern} [{', '.join(qualifiers)}]"


class ModelGovernancePolicy(BaseModel):
    """Ordered model contracts followed by an unmatched default decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    default_action: ModelPolicyAction = ModelPolicyAction.DENY
    rules: list[ModelIdPolicyRule] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _validate_unique_selectors(self) -> "ModelGovernancePolicy":
        selectors = [rule.selector for rule in self.rules]
        if len(selectors) != len(set(selectors)):
            raise ValueError("Model governance rules cannot duplicate a selector")
        return self


class ModelAccessDecision(BaseModel):
    """A governance verdict on one model reference and the rule that decided it.

    ``rule`` is ``None`` when no rule matched and the policy's ``default_action``
    decided. The rule is carried as the domain object, not a rendered string: a
    caller that needs a wire form or an operator-facing sentence formats the
    rule's own fields, so no caller has to parse a format another produced.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: ModelPolicyAction
    rule: ModelIdPolicyRule | None = None

    @property
    def is_allowed(self) -> bool:
        """Whether the verdict permits the model."""
        return self.action is ModelPolicyAction.ALLOW


class ModelCapabilities(BaseModel):
    """Entmoot-relevant capabilities for a discovered model."""

    model_config = ConfigDict(frozen=True)

    chat: bool = False
    seads: bool = False
    streaming: bool = False
    tool_use: bool = False


class ModelAvailability(StrEnum):
    """Operator-facing model availability classification."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNAUTHORIZED = "unauthorized"
    UNSUPPORTED = "unsupported"
    STALE = "stale"
    LEGACY = "legacy"


class DiscoveredModel(BaseModel):
    """A model observed through a provider catalog."""

    ref: ModelRef
    display_name: str
    provider_name: str
    source_type: str
    capabilities: ModelCapabilities
    availability: ModelAvailability
    selectable: bool
    base_selectable: bool = False
    policy_action: ModelPolicyAction = ModelPolicyAction.ALLOW
    policy_match: str | None = None
    disabled_reasons: list[str] = Field(default_factory=list)
    discovered_at: datetime
    stale: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _default_base_selectable(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        data.setdefault("base_selectable", bool(data.get("selectable", False)))
        return data


class ModelCatalog(BaseModel):
    """Cached, cross-region model discovery result."""

    models: list[DiscoveredModel] = Field(default_factory=list)
    refreshed_at: datetime
    stale: bool = False
    errors: dict[str, str] = Field(default_factory=dict)

    def find(self, selector: "ModelRef | str") -> "DiscoveredModel | None":
        """Return the discovered model matching a selector, or None.

        A ``ModelRef`` matches by exact identity key. A bare model id matches any
        discovered entry with that id, preferring selectable entries and then a
        stable order by identity key, so a bare id always resolves the same way.
        """
        if isinstance(selector, ModelRef):
            return next(
                (model for model in self.models if model.ref.key == selector.key),
                None,
            )
        matches = [model for model in self.models if model.ref.model_id == selector]
        if not matches:
            return None
        matches.sort(key=lambda model: (not model.selectable, model.ref.key))
        return matches[0]


class LLMSettings(BaseModel):
    """Singleton platform routing policy."""

    primary: ModelRef | None = None
    fallbacks: list[ModelRef] = Field(default_factory=list)
    model_policy: ModelGovernancePolicy = Field(
        default_factory=ModelGovernancePolicy,
    )
    openai_gateway: OpenAIGatewayConfig | None = Field(
        default=None,
        description="Admin-configured openai_compatible gateway identity. "
        "None defers to EntmootConfig's env-configured gateway.",
    )
    revision: int = Field(default=0, ge=0)
    updated_at: datetime | None = None
    updated_by: str | None = None

    @model_validator(mode="after")
    def _validate_unique_chain(self) -> "LLMSettings":
        refs = ([self.primary] if self.primary else []) + self.fallbacks
        keys = [ref.key for ref in refs]
        if len(keys) != len(set(keys)):
            raise ValueError("Routing policy cannot contain duplicate models")
        return self

    @property
    def candidates(self) -> list[ModelRef]:
        """Primary followed by the configured fallback order."""
        return ([self.primary] if self.primary else []) + list(self.fallbacks)


class LLMSettingsUpdateRequest(BaseModel):
    """Full replacement of the platform routing policy.

    ``primary`` and ``fallbacks`` are full replacements — an omitted ``primary``
    clears the chain (guarded by ``confirm_clear``). ``model_policy`` is the one
    retain-on-omit field: ``None`` keeps the current governance rules rather than
    clearing them, so editing only the model chain cannot silently wipe
    governance. Send an explicit ``ModelGovernancePolicy`` to replace it.

    One contradiction this model cannot catch is a chain the governance policy
    denies: because ``model_policy`` is retain-on-omit, the deciding policy may
    be the stored one, which a validator on the request has no access to. That
    check is ``LLMSettingsService.update``, which raises
    ``ModelChainDeniedError`` (a 422 at ``PUT /admin/llm/settings``).
    """

    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=0)
    primary: ModelRef | None = None
    fallbacks: list[ModelRef] = Field(default_factory=list)
    model_policy: ModelGovernancePolicy | None = None
    openai_gateway: OpenAIGatewayConfig | None = Field(
        default=None,
        description="Replacement openai_compatible gateway identity. Omit to "
        "keep the stored gateway; an explicit null clears it (unlike "
        "model_policy).",
    )
    confirm_clear: bool = False

    @model_validator(mode="after")
    def _validate_request(self) -> "LLMSettingsUpdateRequest":
        """Reject the contradictions visible from the request alone.

        Covers duplicate chain members, fallbacks with no primary, and an
        unconfirmed clear. Governance denial is deliberately absent: it needs
        the stored policy and is enforced by ``LLMSettingsService``.

        Returns:
            The validated request.

        Raises:
            ValueError: If the chain duplicates a model, carries fallbacks with
                no primary, or clears the chain without ``confirm_clear``.
        """
        LLMSettings(primary=self.primary, fallbacks=self.fallbacks)
        if self.primary is None and self.fallbacks:
            raise ValueError("Fallbacks require a primary model")
        if self.primary is None and not self.confirm_clear:
            raise ValueError(
                "Clearing the routing chain requires confirm_clear to be true"
            )
        return self

    @property
    def candidates(self) -> list[ModelRef]:
        """Primary followed by the submitted fallback order; empty on a clear."""
        return ([self.primary] if self.primary else []) + list(self.fallbacks)


class LLMSettingsHistoryEntry(BaseModel):
    """Append-only snapshot of a platform policy mutation."""

    id: int
    revision: int
    primary: ModelRef | None = None
    fallbacks: list[ModelRef] = Field(default_factory=list)
    model_policy: ModelGovernancePolicy = Field(
        default_factory=ModelGovernancePolicy,
    )
    openai_gateway: OpenAIGatewayConfig | None = None
    action: str
    changed_at: datetime
    changed_by: str


class ModelDiscoveryStatus(BaseModel):
    """Progress and last outcome of admin-triggered model discovery.

    ``running`` reflects the in-flight refresh task; the remaining fields
    describe the last persisted snapshot (``None``/empty when no discovery has
    ever completed). ``errors`` keys are provider / ``provider:region``.
    """

    running: bool = False
    refreshed_at: datetime | None = None
    model_count: int | None = None
    stale: bool | None = None
    errors: dict[str, str] = Field(default_factory=dict)


class ModelTestRequest(BaseModel):
    """Request an actual minimal inference against one model."""

    ref: ModelRef


class ModelTestResult(BaseModel):
    """Result of a minimal provider inference."""

    ref: ModelRef
    success: bool
    latency_ms: int
    error: str | None = None
    tool_use_unsupported: bool = False
    verification_persisted: bool = Field(
        default=False,
        description="Whether a successful probe's verified tool-use mark was "
        "written to the durable catalog snapshot. False when the write was "
        "deferred (a discovery refresh held the catalog lock past the bound) or "
        "there was no catalog row to mark; re-probe to persist it.",
    )


__all__ = [
    "DiscoveredModel",
    "IModelRoutingSession",
    "LLMProvider",
    "LLMSettings",
    "ModelAccessDecision",
    "ModelGovernancePolicy",
    "ModelIdPolicyRule",
    "LLMSettingsHistoryEntry",
    "LLMSettingsUpdateRequest",
    "ModelAvailability",
    "ModelCapabilities",
    "ModelPolicyAction",
    "ModelCatalog",
    "ModelDiscoveryStatus",
    "ModelRef",
    "ModelRoutingScope",
    "ModelSelector",
    "ModelTestRequest",
    "ModelTestResult",
    "OPENAI_COMPATIBLE_REGION",
    "OpenAIGatewayConfig",
    "TOOL_CAPABILITY_UNSUPPORTED",
    "TOOL_CAPABILITY_UNVERIFIED",
]

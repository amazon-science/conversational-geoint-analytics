"""LLM provider adapter port.

Everything that varies per provider lives behind ``LLMProviderAdapter``; the
catalog core, model factory, and routing session are provider-neutral and
dispatch through the ``LLMProvider`` enum → adapter mapping. This module is the
port itself and its shared helpers; the concrete mapping is assembled by
``create_provider_adapters`` in ``model_factory`` (the composition root that may
import both this port and the adapters without an import cycle).

**Adding a provider** (e.g. an OpenAI-spec endpoint, a LiteLLM proxy, a KServe
InferenceService): write one module implementing ``LLMProviderAdapter``, add its
``LLMProvider`` enum value, and register it in ``create_provider_adapters``
(``model_factory``). The ``test_provider_factory`` property test then requires
every enum member to have an adapter, so the seam cannot silently regress. No
edits to the catalog core, routing, or the model factory class are needed.

The port carries no deployment concept (region, partition): those are one
adapter's enumeration strategy, not part of the contract. ``discover`` returns a
whole-provider result; an AWS adapter fans out over regions internally (see
``fangorn.entmoot.infrastructure.llm.aws``), a SaaS adapter hits one endpoint.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

import httpx
import openai
from botocore.exceptions import ClientError
from pydantic import BaseModel, Field

from fangorn.entmoot.domain.models.llm import (
    TOOL_CAPABILITY_UNSUPPORTED,
    TOOL_CAPABILITY_UNVERIFIED,
    DiscoveredModel,
    LLMProvider,
    ModelRef,
)

if TYPE_CHECKING:
    from strands.models.model import Model

TOOL_PROBE_NAME = "fangorn_capability_probe"
# Operator-facing verdict when a probe truncates before a tool call. One source
# for the message (the per-provider *detection* differs — incomplete_details /
# finish_reason / stopReason — but the verdict handed to the operator is one).
PROBE_TRUNCATED_MESSAGE = (
    "Probe truncated at the output-token budget before a tool call"
)
# Room for the probe turn to end on its own stop reason rather than truncation.
# The tool call is ~18 tokens, but a budget sized to that truncates before it,
# and (reasoning models bill hidden reasoning here too) even 500 can truncate.
# Truncation no longer reads as a refusal: adapters branch on the stop reason and
# raise ``ModelProbeInconclusive`` when the budget, not the model, ended the turn.
MODEL_TEST_MAX_TOKENS = 500
# Shared tool-use probe payload so the prompt/description can't drift between
# adapters. Request shape (Responses vs Chat Completions) differs per adapter.
TOOL_PROBE_INPUT = f"Call the {TOOL_PROBE_NAME} tool with no arguments."
PROBE_TOOL_DESCRIPTION = "Verifies that this model accepts tool definitions."
# HTTP statuses that condemn a routing candidate (auth/not-found) while still
# permitting fallback. Shared so a change applies to every provider at once.
CANDIDATE_FAILURE_HTTP_STATUS = frozenset({401, 403, 404})
TOOL_CAPABILITY_VERIFIED_AT = "tool_use_verified_at"
# Metadata marker for an availability verdict that is inconclusive rather than
# negative (the lookup itself failed — throttle, timeout). The catalog merge
# treats a prior conclusive verdict as better evidence than this marker.
AVAILABILITY_UNVERIFIED = "availability_unverified"
_SAFE_ERROR_MAX_LENGTH = 240


class ModelToolProbeError(RuntimeError):
    """Raised when inference succeeds without the required tool invocation."""


class ModelProbeInconclusive(RuntimeError):
    """Raised when a probe cannot reach a tool-use verdict either way.

    The turn ended without a tool call for a reason that is *not* a refusal —
    typically truncation (the model hit the output-token budget, often on hidden
    reasoning, before emitting the call). Distinct from ``ModelToolProbeError``
    so ``test_model`` reports "could not verify" rather than durably marking the
    model as not supporting tools; mirrors the availability axis's
    inconclusive-vs-negative distinction (``AVAILABILITY_UNVERIFIED``)."""


# Verdict when a probe gets no tool call and the turn was not truncated.
PROBE_NO_TOOL_CALL_VERDICT = (
    "Model did not invoke the required tool during the capability probe"
)


def raise_probe_verdict(*, has_probe_call: bool, was_truncated: bool) -> None:
    """Raise the tool-use probe verdict, or return when the probe passed.

    Raises:
        ModelProbeInconclusive: No call, but the budget (not the model) ended
            the turn.
        ModelToolProbeError: No call and the turn ran to its own stop.
    """
    if has_probe_call:
        return
    if was_truncated:
        raise ModelProbeInconclusive(PROBE_TRUNCATED_MESSAGE)
    raise ModelToolProbeError(PROBE_NO_TOOL_CALL_VERDICT)


class ProviderDiscovery(BaseModel):
    """One provider's complete discovery result.

    ``errors`` keys are adapter-chosen (a region for the AWS adapters, an
    endpoint label for a SaaS adapter); the catalog core namespaces them as
    ``"{provider}:{key}"`` in ``ModelCatalog.errors``.
    """

    models: list[DiscoveredModel] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)


class LLMProviderAdapter(Protocol):
    """Everything Entmoot needs from one LLM provider surface."""

    provider: ClassVar[LLMProvider]

    async def discover(self) -> ProviderDiscovery:
        """Enumerate every model this provider can serve, however deployed.

        Adapters declare ``routing_scope``/``geography`` on each ``ModelRef``;
        the core never infers routing. Reachability failures are captured in
        ``ProviderDiscovery.errors`` rather than raised.
        """
        ...

    async def probe_model(self, ref: ModelRef) -> str | None:
        """Run the minimal tool-use verification inference.

        Returns on success, optionally reporting the invocation surface the
        probe proved the model speaks (a provider-defined tag the catalog stamps
        onto the discovered ``ModelRef.api_surface``); ``None`` when the provider
        has no surface distinction. Raises ``ModelToolProbeError`` when the model
        answers without calling ``TOOL_PROBE_NAME``, or the provider error
        otherwise.
        """
        ...

    def create_model(self, ref: ModelRef) -> Model:
        """Build the concrete Strands model for a discovered reference.

        A provider that exposes more than one invocation surface reads
        ``ref.api_surface`` (set by a prior probe) to pick it; ``None`` means the
        adapter's default surface.
        """
        ...

    def is_candidate_failure(self, error: Exception) -> bool:
        """Whether an error condemns this candidate but permits routing fallback.

        Only per-candidate-permanent conditions (authorization, missing
        model/route, model-not-ready) and transport/timeout failures that
        survive the provider SDK's own retry policy. Transient throttling is
        the SDK retry layer's job, not routing's.
        """
        ...

    # -- optional hooks ----------------------------------------------------

    async def refresh_overrides(self) -> None:
        """Re-read admin-stored config so a later sync ``create_model`` sees it."""

    async def aclose(self) -> None:
        """Close any long-lived clients the adapter owns, on shutdown."""

    def auth_warning(self) -> str | None:
        """A startup warning for a valid-but-likely-wrong auth config, else None."""
        return None


def client_error_code(error: Exception) -> str:
    """Extract a boto ``ClientError`` code, or an empty string."""
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", ""))
    return ""


def openai_error_fields(error: Exception) -> dict[str, str]:
    """Extract ``message``/``code`` from an OpenAI-SDK error's JSON body.

    Duck-typed so the neutral port need not import the provider SDK. Accepts
    both shapes Mantle and classic OpenAI use — fields flat at the top level, or
    nested under ``"error"``. Returns ``{}`` when the body is not that shape.
    """
    body = getattr(error, "body", None)
    if not isinstance(body, dict):
        return {}
    nested = body.get("error")
    detail = nested if isinstance(nested, dict) else body
    return {
        "message": str(detail.get("message", "")),
        "code": str(detail.get("code") or detail.get("type") or ""),
    }


# Roomier than _SAFE_ERROR_MAX_LENGTH (240): probe_error surfaces the provider's
# full validation sentence — e.g. "on-demand ... not supported, use an inference
# profile" — which runs longer than a code-only summary but must still be bounded.
_PROBE_ERROR_MAX_LENGTH = 400


def probe_error(error: Exception) -> str:
    """Operator-facing probe-failure detail — the provider's own message, bounded.

    Unlike :func:`safe_error` (code-only for a boto ``ClientError``, used by
    discovery logging), this surfaces the AWS ``Error.Message`` so an operator
    reading ``ModelTestResult.error`` can tell three otherwise-identical
    ``ValidationException``s apart: a bare regional id needing an inference
    profile ("on-demand … not supported, use an inference profile"), a
    temperature rejection ("This model doesn't support the temperature field"),
    and the tool-use verdict. AWS validation messages carry no credentials, but
    the message is still length-bounded to guard against an unexpectedly large
    body.

    OpenAI-compatible providers (Bedrock Mantle) return the same operator-facing
    detail as a JSON error body rather than a boto ``ClientError`` — e.g. "does
    not support the '/v1/responses' API" or "does not support tool_choice
    'required'". :func:`safe_error` reduces those to a bare "HTTP 400", which
    hides exactly the distinction an operator needs, so the JSON ``error.message``
    is surfaced (bounded) too. Anything else falls through to :func:`safe_error`.
    """
    if isinstance(error, ClientError):
        aws = error.response.get("Error", {})
        code = str(aws.get("Code", "")) or type(error).__name__
        message = str(aws.get("Message", "")).strip()
        detail = f"{code}: {message}" if message else code
        return detail[:_PROBE_ERROR_MAX_LENGTH]
    fields = openai_error_fields(error)
    message = fields.get("message", "").strip()
    if message:
        code = fields.get("code", "").strip()
        summary = f"{code}: {message}" if code else message
        return summary[:_PROBE_ERROR_MAX_LENGTH]
    return safe_error(error)


def safe_error(error: Exception) -> str:
    """Bounded, log-safe error summary spanning boto, httpx, and OpenAI errors."""
    code = client_error_code(error)
    if code:
        return f"{type(error).__name__}: {code}"
    # Both httpx.HTTPStatusError and openai.APIStatusError carry the failed
    # response as an httpx.Response; duck-type on it so the neutral port need not
    # import a provider SDK.
    response = getattr(error, "response", None)
    if isinstance(response, httpx.Response):
        return f"HTTP {response.status_code} from provider catalog"
    return f"{type(error).__name__}: {str(error)[:_SAFE_ERROR_MAX_LENGTH]}"


def is_openai_sdk_candidate_failure(error: Exception) -> bool:
    """Whether an OpenAI-SDK error condemns this candidate but permits fallback.

    Shared by every adapter speaking to its provider through the OpenAI SDK
    (Bedrock Mantle, ``openai_compatible``). A transport failure is always
    terminal; an HTTP-status failure is terminal only for
    ``CANDIDATE_FAILURE_HTTP_STATUS`` — anything else is the SDK retry layer's
    job.
    """
    if isinstance(error, (openai.APIConnectionError, httpx.TransportError)):
        return True
    if isinstance(error, openai.APIStatusError):
        return error.status_code in CANDIDATE_FAILURE_HTTP_STATUS
    return False


def feature_enabled(features: Any, needle: str) -> bool:
    """Whether a feature key is present and truthy across dict/list/str shapes."""
    if isinstance(features, dict):
        return any(
            needle in str(key).lower() and bool(value)
            for key, value in features.items()
        )
    if isinstance(features, list):
        return any(needle in str(value).lower() for value in features)
    return needle in str(features).lower()


def json_safe(value: Any) -> dict[str, Any]:
    """Round-trip a provider payload through JSON so it is store-safe."""
    return json.loads(json.dumps(value, default=str))


__all__ = [
    "LLMProviderAdapter",
    "ModelProbeInconclusive",
    "ModelToolProbeError",
    "PROBE_NO_TOOL_CALL_VERDICT",
    "ProviderDiscovery",
    "TOOL_PROBE_NAME",
    "PROBE_TRUNCATED_MESSAGE",
    "MODEL_TEST_MAX_TOKENS",
    "TOOL_PROBE_INPUT",
    "PROBE_TOOL_DESCRIPTION",
    "CANDIDATE_FAILURE_HTTP_STATUS",
    "probe_error",
    "raise_probe_verdict",
    "AVAILABILITY_UNVERIFIED",
    "TOOL_CAPABILITY_VERIFIED_AT",
    "TOOL_CAPABILITY_UNVERIFIED",
    "TOOL_CAPABILITY_UNSUPPORTED",
    "client_error_code",
    "feature_enabled",
    "is_openai_sdk_candidate_failure",
    "json_safe",
    "openai_error_fields",
    "safe_error",
]

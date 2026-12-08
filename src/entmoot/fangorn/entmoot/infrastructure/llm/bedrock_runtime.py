"""Bedrock Runtime provider adapter.

Discovers foundation models and system/application inference profiles across the
account's Bedrock regions, builds ``BedrockModel`` instances (with transcript
validation), and owns the Bedrock-specific routing knowledge — CRIS geography
inference and the error taxonomy that permits cross-candidate fallback.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, ClassVar

from botocore.config import Config as BotoConfig
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from strands.models import CacheConfig
from strands.models.bedrock import BedrockModel
from strands.models.model import Model
from strands.types.content import Messages, SystemContentBlock
from strands.types.exceptions import ModelThrottledException
from strands.types.tools import ToolChoice, ToolSpec

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelRef,
    ModelRoutingScope,
)
from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
    BedrockTranscriptError,
    prepare_bedrock_transcript,
    validate_bedrock_transcript,
)
from fangorn.entmoot.infrastructure.llm import base
from fangorn.entmoot.infrastructure.llm.aws import (
    classify_capabilities,
    classify_compatibility,
    discover_across_regions,
    json_safe,
    resolve_regions,
)
from fangorn.heartwood.aws import aws_client, get_aws_session
from fangorn.heartwood.logging import logger

_INFERENCE_PROFILE_PAGE_SIZE = 1000
_AVAILABILITY_CONCURRENCY = 8

# Per-candidate-permanent Bedrock error codes: conditions where retrying the
# same model is futile but a different candidate may succeed. Transient codes
# (throttling, service-unavailable, 5xx) are deliberately absent — boto's
# adaptive retry mode owns those before they reach routing.
_CANDIDATE_FAILURE_CODES = frozenset({
    "AccessDeniedException",
    "UnauthorizedException",
    "ResourceNotFoundException",
    "ModelNotReadyException",
    "ModelTimeoutException",
})


def _infer_profile_route(
    profile_id: str, profile_type: str
) -> tuple[ModelRoutingScope, str | None]:
    """Declare the routing scope of a Bedrock inference profile.

    Application profiles embed a region in their ARN; system-defined profiles
    are cross-region and carry their geography as the id prefix (``us.``,
    ``eu.``, ``global.`` …), which is read straight off the resource id.
    """
    if profile_type.upper() == "APPLICATION":
        return ModelRoutingScope.APPLICATION_PROFILE, None
    resource_id = profile_id.rsplit("/", maxsplit=1)[-1]
    geography = resource_id.partition(".")[0].lower()
    return ModelRoutingScope.CRIS, geography or None


def _is_forced_tool_choice_unsupported(error: ClientError) -> bool:
    """Whether Converse rejected a forced ``toolChoice`` (the model allows auto)."""
    err = error.response.get("Error", {})
    message = str(err.get("Message", "")).lower()
    return err.get("Code") == "ValidationException" and "tool_choice" in message


class ValidatedBedrockModel(BedrockModel):
    """Strands Bedrock model that enforces exact tool-call transcript pairing."""

    def format_request(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt_content: list[SystemContentBlock] | None = None,
        tool_choice: ToolChoice | None = None,
        dynamic_trailing_blocks: int = 0,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Repair unambiguous gaps and validate the final provider request."""
        try:
            preparation = prepare_bedrock_transcript(messages)
        except BedrockTranscriptError as error:
            logger.error(
                "Rejected invalid Bedrock transcript",
                boundary="strands_input",
                reason=error.reason,
                message_index=error.message_index,
            )
            raise

        request = super().format_request(
            preparation.messages,
            tool_specs=tool_specs,
            system_prompt_content=system_prompt_content,
            tool_choice=tool_choice,
            dynamic_trailing_blocks=dynamic_trailing_blocks,
            **kwargs,
        )

        try:
            validate_bedrock_transcript(request["messages"])
        except BedrockTranscriptError as error:
            logger.error(
                "Rejected invalid Bedrock transcript",
                boundary="strands_formatted_request",
                reason=error.reason,
                message_index=error.message_index,
            )
            raise

        if repairs := preparation.repairs:
            logger.warning(
                "Repaired Bedrock transcript",
                boundary="strands_input",
                **repairs,
            )
        if preparation.reframed_context_status:
            logger.debug(
                "Reframed context-status telemetry",
                boundary="strands_input",
                reframed=preparation.reframed_context_status,
            )
        return request

    def _build_tools_cache_point(self) -> list[dict[str, Any]]:
        """Omit the tool-list cache point for models without a caching strategy.

        Strands gates the system-prompt cache point on the resolved cache
        strategy but appends the ``cache_tools`` point unconditionally. Bedrock
        rejects a request carrying a ``cachePoint`` for a model that does not
        support prompt caching (e.g. ``us.xai.grok-4.6``) with
        AccessDeniedException, so the tool point follows the same gate.

        Returns:
            The Strands tool cache point, or an empty list when the model has
            no caching strategy.
        """
        if self._cache_strategy is None:
            return []
        return super()._build_tools_cache_point()


class BedrockRuntimeAdapter(base.LLMProviderAdapter):
    """Provider adapter for AWS Bedrock Runtime (converse API)."""

    provider: ClassVar[LLMProvider] = LLMProvider.BEDROCK_RUNTIME

    def __init__(
        self,
        *,
        config: EntmootConfig | None = None,
        region_scope: str = "all-regions",
        default_region: str | None = None,
        max_parallel_regions: int = 6,
        regions: list[str] | None = None,
    ) -> None:
        self._config = config or EntmootConfig()
        self._default_region = default_region or self._config.aws_region
        self._region_scope = region_scope
        self._max_parallel = max_parallel_regions
        self._regions_override = regions
        self._partition = get_aws_session().get_partition_for_region(
            self._default_region
        )
        # Discovery boto client: short timeouts, minimal retries — the fan-out
        # visits many regions and must fail fast on an unreachable one.
        self._catalog_config = BotoConfig(
            connect_timeout=self._config.catalog_connect_timeout,
            read_timeout=self._config.catalog_read_timeout,
            retries={
                "max_attempts": self._config.catalog_max_attempts,
                "mode": "adaptive",
            },
        )
        # Inference boto client: a generous read timeout matters for code-native
        # turns where large context pushes time-to-first-token past the 60s boto
        # default. Built once and reused.
        self._model_config = BotoConfig(
            read_timeout=self._config.bedrock_read_timeout,
            connect_timeout=self._config.bedrock_connect_timeout,
            retries={
                "max_attempts": self._config.bedrock_max_retries,
                "mode": "adaptive",
            },
        )

    async def discover(self) -> base.ProviderDiscovery:
        regions = await resolve_regions(
            region_scope=self._region_scope,
            default_region=self._default_region,
            partition=self._partition,
            override=self._regions_override,
        )
        return await discover_across_regions(
            regions, self._discover_region, max_parallel=self._max_parallel
        )

    async def _discover_region(self, region: str) -> list[DiscoveredModel]:
        observed_at = datetime.now(UTC)
        models: list[DiscoveredModel] = []
        async with aws_client(
            "bedrock",
            region_name=region,
            config=self._catalog_config,
        ) as client:
            response = await client.list_foundation_models()
            summaries = [
                summary
                for summary in response.get("modelSummaries", [])
                if summary.get("modelId")
            ]
            semaphore = asyncio.Semaphore(_AVAILABILITY_CONCURRENCY)

            async def _availability(model_id: str) -> dict[str, Any]:
                async with semaphore:
                    return await client.get_foundation_model_availability(
                        modelId=model_id
                    )

            availabilities = await asyncio.gather(
                *(_availability(str(summary["modelId"])) for summary in summaries),
                return_exceptions=True,
            )
            for summary, result in zip(summaries, availabilities, strict=True):
                if isinstance(result, BaseException):
                    # Only a genuine availability-lookup failure (throttle,
                    # timeout, transport, service error) is inconclusive and gets
                    # carried as unverified. Anything else — a CancelledError, a
                    # KeyError from a payload-shape change, any programming bug —
                    # is not a per-model verdict and must surface, not be masked
                    # as N degraded models.
                    if not isinstance(result, (BotoCoreError, ClientError)):
                        raise result
                    availability, availability_error = {}, result
                else:
                    availability, availability_error = result, None
                models.append(
                    self._runtime_model_from_summary(
                        summary,
                        region=region,
                        observed_at=observed_at,
                        availability=availability,
                        availability_error=availability_error,
                    )
                )

            token: str | None = None
            while True:
                kwargs: dict[str, Any] = {"maxResults": _INFERENCE_PROFILE_PAGE_SIZE}
                if token:
                    kwargs["nextToken"] = token
                response = await client.list_inference_profiles(**kwargs)
                for summary in response.get("inferenceProfileSummaries", []):
                    models.append(
                        self._runtime_profile_from_summary(
                            summary,
                            region=region,
                            observed_at=observed_at,
                        )
                    )
                token = response.get("nextToken")
                if not token:
                    break
        return models

    def _runtime_model_from_summary(
        self,
        summary: dict[str, Any],
        *,
        region: str,
        observed_at: datetime,
        availability: dict[str, Any],
        availability_error: Exception | None,
    ) -> DiscoveredModel:
        model_id = str(summary["modelId"])
        lifecycle = str((summary.get("modelLifecycle") or {}).get("status", ""))
        streaming = bool(summary.get("responseStreamingSupported"))
        capabilities, base_compatible, tool_capability_known = classify_capabilities(
            model_id,
            has_text_input="TEXT" in summary.get("inputModalities", []),
            has_text_output="TEXT" in summary.get("outputModalities", []),
            streaming=streaming,
            metadata=summary,
        )
        reasons: list[str] = []
        status = ModelAvailability.AVAILABLE
        availability_unverified = False
        if availability_error is not None:
            code = base.client_error_code(availability_error)
            if code in {"AccessDeniedException", "UnauthorizedException"}:
                status = ModelAvailability.UNAUTHORIZED
                reasons.append("The platform role is not authorized for this model")
            else:
                # Inconclusive, not a verdict: the lookup itself failed
                # (throttle, timeout, transport). Fail closed here, but mark it
                # so the catalog merge can prefer a prior conclusive verdict.
                status = ModelAvailability.UNAVAILABLE
                reasons.append("Model availability could not be verified")
                availability_unverified = True
        else:
            if availability.get("authorizationStatus") == "NOT_AUTHORIZED":
                status = ModelAvailability.UNAUTHORIZED
                reasons.append("The platform role is not authorized for this model")
            if availability.get("entitlementAvailability") == "NOT_AVAILABLE":
                status = ModelAvailability.UNAVAILABLE
                reasons.append("Model entitlement is not available")
            if availability.get("regionAvailability") == "NOT_AVAILABLE":
                status = ModelAvailability.UNAVAILABLE
                reasons.append("Model is unavailable in this region")
            agreement = availability.get("agreementAvailability") or {}
            if agreement.get("status") not in (None, "AVAILABLE"):
                status = ModelAvailability.UNAVAILABLE
                reasons.append(
                    agreement.get("errorMessage")
                    or "Required model agreement is not available"
                )
        if lifecycle == "LEGACY":
            # Bedrock's modelLifecycle.status is ACTIVE | LEGACY. A legacy model
            # still serves but is aging out — surface it distinctly for operator
            # visibility rather than folding it into UNAVAILABLE, but never
            # override a more severe finding (unauthorized/entitlement) above.
            if status == ModelAvailability.AVAILABLE:
                status = ModelAvailability.LEGACY
            reasons.append("Model is legacy and aging out")
        elif lifecycle and lifecycle != "ACTIVE":
            status = ModelAvailability.UNAVAILABLE
            reasons.append(f"Model lifecycle is {lifecycle.lower()}")
        status, selectable = classify_compatibility(
            status,
            reasons,
            capabilities=capabilities,
            base_compatible=base_compatible,
            tool_capability_known=tool_capability_known,
        )

        metadata = json_safe(summary)
        if availability_unverified:
            metadata[base.AVAILABILITY_UNVERIFIED] = True
        return DiscoveredModel(
            ref=ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id=model_id,
                region=region,
                routing_scope=ModelRoutingScope.REGIONAL,
            ),
            display_name=str(summary.get("modelName") or model_id),
            provider_name=str(summary.get("providerName") or "AWS Bedrock"),
            source_type="foundation_model",
            capabilities=capabilities,
            availability=status,
            selectable=selectable,
            base_selectable=selectable,
            disabled_reasons=reasons,
            discovered_at=observed_at,
            metadata=metadata,
        )

    def _runtime_profile_from_summary(
        self,
        summary: dict[str, Any],
        *,
        region: str,
        observed_at: datetime,
    ) -> DiscoveredModel:
        model_id = str(summary.get("inferenceProfileId", ""))
        status_text = str(summary.get("status", ""))
        profile_type = str(summary.get("type", ""))
        routing_scope, geography = _infer_profile_route(model_id, profile_type)
        capabilities, base_compatible, tool_capability_known = classify_capabilities(
            model_id,
            has_text_input=True,
            has_text_output=True,
            streaming=True,
            metadata=summary,
        )
        reasons: list[str] = []
        availability = ModelAvailability.AVAILABLE
        if status_text != "ACTIVE":
            availability = ModelAvailability.UNAVAILABLE
            reasons.append(f"Inference profile status is {status_text.lower()}")
        availability, selectable = classify_compatibility(
            availability,
            reasons,
            capabilities=capabilities,
            base_compatible=base_compatible,
            tool_capability_known=tool_capability_known,
        )
        return DiscoveredModel(
            ref=ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id=model_id,
                region=region,
                routing_scope=routing_scope,
                geography=geography,
            ),
            display_name=str(summary.get("inferenceProfileName") or model_id),
            provider_name="AWS Bedrock",
            source_type="inference_profile",
            capabilities=capabilities,
            availability=availability,
            selectable=selectable,
            base_selectable=selectable,
            disabled_reasons=reasons,
            discovered_at=observed_at,
            metadata=json_safe(summary),
        )

    async def probe_model(self, ref: ModelRef) -> str | None:
        # Single surface (Converse) — a successful probe reports no surface.
        async with aws_client(
            "bedrock-runtime",
            region_name=ref.region,
            config=self._catalog_config,
        ) as client:
            try:
                response = await self._probe_call(
                    client, ref, {"tool": {"name": base.TOOL_PROBE_NAME}}
                )
            except ClientError as error:
                if not _is_forced_tool_choice_unsupported(error):
                    raise
                # Claude Sonnet 5.5 and later reject forced tool choice but
                # still call the tool under auto; the check below still asserts
                # the named tool was called.
                logger.info(
                    "Bedrock model requires toolChoice=auto; retrying probe",
                    model_id=ref.model_id,
                    region=ref.region,
                )
                response = await self._probe_call(client, ref, {"auto": {}})
        output = response.get("output")
        message = output.get("message") if isinstance(output, dict) else None
        content = message.get("content", []) if isinstance(message, dict) else []
        has_probe_call = any(
            isinstance(block, dict)
            and isinstance(block.get("toolUse"), dict)
            and block["toolUse"].get("name") == base.TOOL_PROBE_NAME
            for block in content
        )
        if not has_probe_call:
            base.raise_probe_verdict(
                has_probe_call=has_probe_call,
                was_truncated=response.get("stopReason") == "max_tokens",
            )

    @staticmethod
    async def _probe_call(
        client: Any, ref: ModelRef, tool_choice: dict[str, Any]
    ) -> dict[str, Any]:
        """Send the tool-acceptance probe with the given Converse toolChoice."""
        return await client.converse(
            modelId=ref.model_id,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "text": (
                                f"Call the {base.TOOL_PROBE_NAME} tool "
                                "with no arguments."
                            )
                        }
                    ],
                }
            ],
            toolConfig={
                "tools": [
                    {
                        "toolSpec": {
                            "name": base.TOOL_PROBE_NAME,
                            "description": (
                                "Verifies that this model accepts tool definitions."
                            ),
                            "inputSchema": {
                                "json": {
                                    "type": "object",
                                    "properties": {},
                                    "additionalProperties": False,
                                }
                            },
                        }
                    }
                ],
                "toolChoice": tool_choice,
            },
            # No temperature — some Bedrock models (OpenAI reasoning-style)
            # reject the field, and the tool-acceptance probe only needs
            # maxTokens.
            inferenceConfig={
                "maxTokens": base.MODEL_TEST_MAX_TOKENS,
            },
        )

    def create_model(self, ref: ModelRef) -> Model:
        cfg = self._config
        kwargs: dict[str, Any] = {
            "model_id": ref.model_id,
            "region_name": ref.region,
            "max_tokens": cfg.bedrock_max_tokens,
            "boto_client_config": self._model_config,
        }
        if cfg.bedrock_prompt_caching:
            # Auto prompt caching: Bedrock places a cache point at the end of the
            # last user message so each agentic cycle re-reads the large stable
            # prefix (system prompt + SDK catalog + tool defs + prior turns) from
            # cache. strategy="auto" is a no-op unless the model id resolves to a
            # cache-capable Claude/Nova model, so it's safe to always request.
            # cache_tools caches the tool-definition block too.
            kwargs["cache_config"] = CacheConfig(strategy="auto")
            kwargs["cache_tools"] = "default"
        return ValidatedBedrockModel(**kwargs)

    def is_candidate_failure(self, error: Exception) -> bool:
        if isinstance(
            error,
            (
                ConnectTimeoutError,
                EndpointConnectionError,
                ReadTimeoutError,
                ModelThrottledException,
            ),
        ):
            # Transport/connect failures and strands' post-adaptive-retry throttle
            # signal are terminal for this candidate; try the next one.
            return True
        if isinstance(error, ClientError):
            response = error.response
            status = int(response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            code = str(response.get("Error", {}).get("Code", ""))
            return (
                code in _CANDIDATE_FAILURE_CODES
                or status in base.CANDIDATE_FAILURE_HTTP_STATUS
            )
        return False


__all__ = ["BedrockRuntimeAdapter", "ValidatedBedrockModel"]

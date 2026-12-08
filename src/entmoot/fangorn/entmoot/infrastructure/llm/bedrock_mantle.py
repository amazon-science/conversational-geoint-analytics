"""Bedrock Mantle provider adapter.

Bedrock Mantle is an OpenAI-compatible endpoint reached purely through the OpenAI
SDK: discovery lists models via the *list models* endpoint, and each model is
invoked on one of Mantle's API surfaces. Mantle serves models on more than one
surface (the Responses API and Chat Completions) and its listing does not declare
which a given model speaks, so the surface is established by ``probe_model`` and
stamped onto ``ModelRef.api_surface``; ``create_model`` then builds the matching
Strands model. Each surface lives behind a ``_MantleSurface`` strategy, so adding
one (e.g. the Anthropic Messages API) is a new strategy class, not another branch.
The SDK owns regional endpoint resolution and Mantle auth (via
``resolve_bedrock_client_args``), so the adapter mints no tokens.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from enum import StrEnum
from http import HTTPStatus
from typing import Any, ClassVar

import openai
from openai.types.responses import ResponseFunctionToolCall
from strands.models._openai_bedrock import resolve_bedrock_client_args
from strands.models.model import Model
from strands.models.openai import OpenAIModel
from strands.models.openai_responses import OpenAIResponsesModel
from strands.types.content import Messages, SystemContentBlock
from strands.types.streaming import StreamEvent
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
    reframe_context_status_on_tool_results,
)
from fangorn.entmoot.infrastructure.llm import base
from fangorn.entmoot.infrastructure.llm.aws import (
    CatalogSourceUnavailable,
    classify_capabilities,
    classify_compatibility,
    discover_across_regions,
    feature_enabled,
    is_name_resolution_error,
    json_safe,
    resolve_regions,
)
from fangorn.heartwood.aws import get_aws_session
from fangorn.heartwood.config import TIMEOUTS
from fangorn.heartwood.logging import logger


class MantleApiSurface(StrEnum):
    """Invocation surfaces Mantle exposes for its OpenAI-compatible models.

    The catalog stamps the probed value onto ``ModelRef.api_surface`` (a neutral
    ``str``); this enum is the closed set the adapter — and its tests — use.
    """

    RESPONSES = "responses"
    CHAT_COMPLETIONS = "chat_completions"


class _SurfaceUnsupported(RuntimeError):
    """A model does not speak a given surface; the adapter tries the next one.

    Carries the provider error so, if no surface is supported, the adapter can
    re-raise the real validation message rather than this internal signal.
    """

    def __init__(self, original: openai.APIStatusError) -> None:
        super().__init__(str(original))
        self.original = original


def _openai_validation_message(error: openai.APIStatusError) -> str:
    """The provider's validation sentence, lower-cased (empty when absent)."""
    return base.openai_error_fields(error).get("message", "").lower()


def _is_surface_unsupported(message: str, endpoint_path: str) -> bool:
    """Whether the model rejects an API surface entirely.

    Excludes ``tool_choice`` rejections, which also name the endpoint ("does not
    support tool_choice 'required' for /v1/responses API") but mean the surface
    *is* supported — only forced tool choice is not.
    """
    return (
        endpoint_path in message
        and "does not support" in message
        and "tool_choice" not in message
    )


def _is_tool_choice_required_unsupported(message: str) -> bool:
    """Whether the model rejects forced ``tool_choice:"required"`` (allows auto)."""
    return "tool_choice" in message and "required" in message


class _MantleSurface(ABC):
    """One Mantle invocation surface: how to probe it and how to build its model.

    ``probe`` is shared: it forces ``tool_choice:"required"`` and, for a model
    that only permits ``auto``, retries with ``auto`` (still asserting the tool
    was actually called), and raises ``_SurfaceUnsupported`` when the model does
    not speak this surface at all. Subclasses supply only the surface-specific
    request/response check and the Strands model.
    """

    tag: ClassVar[MantleApiSurface]
    endpoint_path: ClassVar[str]

    async def probe(self, ref: ModelRef, client_args: dict[str, Any]) -> None:
        try:
            await self._probe_call(ref, client_args, "required")
        except openai.APIStatusError as error:
            message = _openai_validation_message(error)
            if _is_tool_choice_required_unsupported(message):
                logger.info(
                    "Mantle model requires tool_choice=auto; retrying probe",
                    model_id=ref.model_id,
                    region=ref.region,
                    surface=self.tag.value,
                )
                await self._probe_call(ref, client_args, "auto")
                return
            if _is_surface_unsupported(message, self.endpoint_path):
                raise _SurfaceUnsupported(error) from error
            raise

    @staticmethod
    def _client(ref: ModelRef, client_args: dict[str, Any]) -> openai.AsyncOpenAI:
        # The probe runs inline on the admin request thread and may make several
        # sequential surface/tool_choice calls. ``timeout`` alone is per-attempt;
        # ``max_retries=0`` is what actually bounds each call to the canonical
        # external-request tier, so a throttling endpoint can't stack SDK retries
        # toward the gateway's maxConnectionDuration.
        return openai.AsyncOpenAI(
            timeout=TIMEOUTS.external_request,
            max_retries=0,
            **resolve_bedrock_client_args(
                {"region": ref.region}, client_args, model_id=ref.model_id
            ),
        )

    @abstractmethod
    async def _probe_call(
        self, ref: ModelRef, client_args: dict[str, Any], tool_choice: str
    ) -> None:
        """Invoke the surface once and raise ``ModelToolProbeError`` on no call."""

    @abstractmethod
    def build_model(
        self, config: EntmootConfig, ref: ModelRef, client_args: dict[str, Any]
    ) -> Model:
        """Build the Strands model for this surface."""


class _ResponsesSurface(_MantleSurface):
    tag = MantleApiSurface.RESPONSES
    endpoint_path = "/v1/responses"

    async def _probe_call(
        self, ref: ModelRef, client_args: dict[str, Any], tool_choice: str
    ) -> None:
        async with self._client(ref, client_args) as client:
            response = await client.responses.create(
                model=ref.model_id,
                input=base.TOOL_PROBE_INPUT,
                tools=[
                    {
                        "type": "function",
                        "name": base.TOOL_PROBE_NAME,
                        "description": base.PROBE_TOOL_DESCRIPTION,
                        "parameters": {
                            "type": "object",
                            "properties": {},
                            "required": [],
                            "additionalProperties": False,
                        },
                        "strict": True,
                    }
                ],
                tool_choice=tool_choice,
                max_output_tokens=base.MODEL_TEST_MAX_TOKENS,
                store=False,
            )
        has_probe_call = any(
            isinstance(item, ResponseFunctionToolCall)
            and item.name == base.TOOL_PROBE_NAME
            for item in response.output
        )
        incomplete = getattr(response, "incomplete_details", None)
        was_truncated = getattr(incomplete, "reason", None) == "max_output_tokens"
        base.raise_probe_verdict(
            has_probe_call=has_probe_call, was_truncated=was_truncated
        )

    def build_model(
        self, config: EntmootConfig, ref: ModelRef, client_args: dict[str, Any]
    ) -> Model:
        return _ContextStatusReframingResponsesModel(
            client_args=client_args,
            bedrock_mantle_config={"region": ref.region},
            model_id=ref.model_id,
            stateful=False,
            params={"max_output_tokens": config.bedrock_max_tokens},
        )


class _ChatCompletionsSurface(_MantleSurface):
    tag = MantleApiSurface.CHAT_COMPLETIONS
    endpoint_path = "/v1/chat/completions"

    async def _probe_call(
        self, ref: ModelRef, client_args: dict[str, Any], tool_choice: str
    ) -> None:
        async with self._client(ref, client_args) as client:
            response = await client.chat.completions.create(
                model=ref.model_id,
                messages=[{"role": "user", "content": base.TOOL_PROBE_INPUT}],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": base.TOOL_PROBE_NAME,
                            "description": base.PROBE_TOOL_DESCRIPTION,
                            "parameters": {
                                "type": "object",
                                "properties": {},
                                "required": [],
                            },
                        },
                    }
                ],
                tool_choice=tool_choice,
                max_tokens=base.MODEL_TEST_MAX_TOKENS,
            )
        choice = response.choices[0]
        tool_calls = choice.message.tool_calls or []
        has_probe_call = any(
            call.function.name == base.TOOL_PROBE_NAME for call in tool_calls
        )
        base.raise_probe_verdict(
            has_probe_call=has_probe_call,
            was_truncated=choice.finish_reason == "length",
        )

    def build_model(
        self, config: EntmootConfig, ref: ModelRef, client_args: dict[str, Any]
    ) -> Model:
        return _ContextStatusReframingChatModel(
            client_args=client_args,
            bedrock_mantle_config={"region": ref.region},
            model_id=ref.model_id,
            params={"max_tokens": config.bedrock_max_tokens},
        )


# Preference order: the richer Responses API first, Chat Completions as fallback.
_PROBE_ORDER: tuple[_MantleSurface, ...] = (
    _ResponsesSurface(),
    _ChatCompletionsSurface(),
)
_SURFACE_BY_TAG: dict[MantleApiSurface, _MantleSurface] = {
    surface.tag: surface for surface in _PROBE_ORDER
}
_DEFAULT_SURFACE = _PROBE_ORDER[0]


def _reframed(messages: Messages) -> Messages:
    """Reframe framework context-status on tool-result carriers, logging when it fires.

    Shared by both Mantle wrappers — the Responses surface calls it from
    ``stream`` and the Chat Completions surface from ``format_request``. The two
    overrides can't merge (different parent seams, one an async generator), but
    this reframe-and-log fragment can, so the call and the log line cannot drift
    between them.
    """
    reframed, count = reframe_context_status_on_tool_results(messages)
    if count:
        logger.debug(
            "Reframed framework context-status on the Mantle path",
            reframed=count,
        )
    return reframed


class _ContextStatusReframingResponsesModel(OpenAIResponsesModel):
    """OpenAIResponsesModel that applies the context-status reframe before streaming.

    Strands appends a ``<context-status>`` telemetry block to the last message
    before every model call; on a tool continuation that carrier is a user turn,
    and an un-reframed block makes the model answer "your message came through
    empty." The Bedrock path fixes this in ``ValidatedBedrockModel.format_request``
    via ``prepare_bedrock_transcript``; OpenAIResponsesModel has no
    ``format_request`` (it formats inside ``stream``), so the same reframe sits
    here at the stream boundary — otherwise a Mantle-routed turn still collapses.

    Only ``stream`` is wrapped: ``structured_output`` is a one-shot extraction
    that never rides a tool continuation, so no ``<context-status>`` carrier
    reaches it. The Chat Completions surface, which does have ``format_request``,
    is covered by :class:`_ContextStatusReframingChatModel` instead.
    """

    async def stream(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        *,
        tool_choice: ToolChoice | None = None,
        model_state: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[StreamEvent, None]:
        async for event in super().stream(
            _reframed(messages),
            tool_specs,
            system_prompt,
            tool_choice=tool_choice,
            model_state=model_state,
            **kwargs,
        ):
            yield event


class _ContextStatusReframingChatModel(OpenAIModel):
    """OpenAIModel (Chat Completions surface) that reframes context-status at format time.

    The same collapse the Responses surface has: an un-reframed ``<context-status>``
    block riding a tool-result carrier reads as an empty user turn and the model
    abandons the work. Unlike ``OpenAIResponsesModel``, ``OpenAIModel`` exposes
    ``format_request`` (which serves both ``stream`` and ``structured_output``), so
    the reframe hooks there — one seam covering both methods, the way the Bedrock
    path hooks ``ValidatedBedrockModel.format_request``. This surface is reached
    when a model speaks Chat Completions rather than Responses; without the reframe
    a tool continuation there still collapses.
    """

    def format_request(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        tool_choice: ToolChoice | None = None,
        *,
        system_prompt_content: list[SystemContentBlock] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return super().format_request(
            _reframed(messages),
            tool_specs,
            system_prompt,
            tool_choice,
            system_prompt_content=system_prompt_content,
            **kwargs,
        )


class BedrockMantleAdapter(base.LLMProviderAdapter):
    """Provider adapter for Bedrock Mantle (OpenAI-compatible, multi-surface)."""

    provider: ClassVar[LLMProvider] = LLMProvider.BEDROCK_MANTLE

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
        raw_models = await self._list_catalog(region)
        observed_at = datetime.now(UTC)
        models: list[DiscoveredModel] = []
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or item.get("model_id") or "")
            if not model_id:
                continue
            project_id = item.get("project_id")
            features = item.get("capabilities") or item.get("features") or []
            streaming = feature_enabled(features, "stream")
            if not features:
                streaming = True
            capabilities, base_compatible, tool_capability_known = (
                classify_capabilities(
                    model_id,
                    has_text_input=True,
                    has_text_output=True,
                    streaming=streaming,
                    metadata=item,
                )
            )
            reasons: list[str] = []
            availability = ModelAvailability.AVAILABLE
            item_status = str(item.get("status", "available")).lower()
            if item_status not in {"active", "available", "ready", ""}:
                availability = ModelAvailability.UNAVAILABLE
                reasons.append(f"Mantle model status is {item_status}")
            availability, selectable = classify_compatibility(
                availability,
                reasons,
                capabilities=capabilities,
                base_compatible=base_compatible,
                tool_capability_known=tool_capability_known,
            )
            models.append(
                DiscoveredModel(
                    ref=ModelRef(
                        provider=LLMProvider.BEDROCK_MANTLE,
                        model_id=model_id,
                        region=region,
                        project_id=str(project_id) if project_id else None,
                        routing_scope=ModelRoutingScope.REGIONAL,
                    ),
                    display_name=str(
                        item.get("display_name") or item.get("name") or model_id
                    ),
                    provider_name=str(
                        item.get("owned_by") or item.get("provider") or "Bedrock Mantle"
                    ),
                    source_type="mantle_model",
                    capabilities=capabilities,
                    availability=availability,
                    selectable=selectable,
                    base_selectable=selectable,
                    disabled_reasons=reasons,
                    discovered_at=observed_at,
                    metadata=json_safe(item),
                )
            )
        return models

    async def _list_catalog(self, region: str) -> list[dict[str, Any]]:
        """List the region's Mantle catalog through the OpenAI list-models API.

        The OpenAI SDK resolves the regional endpoint and Mantle auth from the
        region alone (no model id, no minted token). ``Model`` allows extra
        fields, so ``model_dump()`` preserves Mantle's ``capabilities`` /
        ``status`` / ``project_id`` that the typed schema does not name. A region
        that does not offer Mantle fails endpoint DNS resolution (or 404s),
        which is reported as an absent catalog rather than a discovery error.
        """
        resolved = resolve_bedrock_client_args({"region": region})
        try:
            async with openai.AsyncOpenAI(**resolved) as client:
                page = await client.models.list()
        except openai.APIConnectionError as error:
            if is_name_resolution_error(error):
                raise CatalogSourceUnavailable(
                    f"Bedrock Mantle is not offered in {region}"
                ) from error
            raise
        except openai.APIStatusError as error:
            if error.status_code == HTTPStatus.NOT_FOUND:
                raise CatalogSourceUnavailable(
                    f"Bedrock Mantle catalog is not offered in {region}"
                ) from error
            raise
        return [model.model_dump() for model in page.data]

    async def probe_model(self, ref: ModelRef) -> str:
        """Probe tool use and report which surface the model speaks.

        Tries each surface in preference order (Responses, then Chat
        Completions); a surface the model rejects is skipped and the next is
        tried. Returns the tag of the surface that verified, for the catalog to
        stamp onto ``ModelRef.api_surface``. Raises the provider's own error when
        no surface is supported, and ``ModelToolProbeError`` when a supported
        surface answers without the required tool call.
        """
        client_args = self._project_client_args(ref)
        last_unsupported: _SurfaceUnsupported | None = None
        for surface in _PROBE_ORDER:
            try:
                await surface.probe(ref, client_args)
            except _SurfaceUnsupported as unsupported:
                last_unsupported = unsupported
                continue
            if surface is not _DEFAULT_SURFACE:
                logger.info(
                    "Mantle model verified on a fallback surface",
                    model_id=ref.model_id,
                    region=ref.region,
                    surface=surface.tag.value,
                )
            return surface.tag.value
        assert last_unsupported is not None  # loop ran; success returns above
        raise last_unsupported.original

    def create_model(self, ref: ModelRef) -> Model:
        client_args = self._project_client_args(ref)
        surface = _SURFACE_BY_TAG.get(ref.api_surface, _DEFAULT_SURFACE)
        return surface.build_model(self._config, ref, client_args)

    @staticmethod
    def _project_client_args(ref: ModelRef) -> dict[str, Any]:
        """OpenAI client args carrying the Mantle project header when present."""
        if ref.project_id:
            return {"default_headers": {"x-amzn-bedrock-project-id": ref.project_id}}
        return {}

    def is_candidate_failure(self, error: Exception) -> bool:
        """Whether an error condemns this candidate but permits routing fallback."""
        return base.is_openai_sdk_candidate_failure(error)


__all__ = [
    "BedrockMantleAdapter",
    "MantleApiSurface",
]

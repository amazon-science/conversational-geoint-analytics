"""Bedrock Runtime adapter: discovery, probe, route inference, model build."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
)
from strands.models import CacheConfig
from strands.types.exceptions import ModelThrottledException

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    ModelAvailability,
    ModelRef,
    ModelRoutingScope,
)
from fangorn.entmoot.infrastructure.llm import bedrock_runtime as br
from fangorn.entmoot.infrastructure.llm.bedrock_runtime import (
    BedrockRuntimeAdapter,
    _infer_profile_route,
)

_APPLICATION_PROFILE_ID = (
    "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/profile-1"
)


class _ClientCM:
    """Async context manager yielding a fake client, as ``aws_client`` returns."""

    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, *_args: object) -> bool:
        return False


class _RuntimeClient:
    async def list_foundation_models(self) -> dict:
        return {
            "modelSummaries": [
                {
                    "modelId": "anthropic.claude-3-sonnet",
                    "modelName": "Claude Sonnet",
                    "providerName": "Anthropic",
                    "inputModalities": ["TEXT"],
                    "outputModalities": ["TEXT"],
                    "responseStreamingSupported": True,
                    "modelLifecycle": {"status": "ACTIVE"},
                },
                {
                    "modelId": "anthropic.claude-3-haiku",
                    "modelName": "Claude Haiku",
                    "providerName": "Anthropic",
                    "inputModalities": ["TEXT"],
                    "outputModalities": ["TEXT"],
                    "responseStreamingSupported": True,
                    "modelLifecycle": {"status": "ACTIVE"},
                },
            ]
        }

    async def get_foundation_model_availability(self, *, modelId: str) -> dict:
        if modelId.endswith("haiku"):
            raise ClientError(
                {
                    "Error": {"Code": "AccessDeniedException"},
                    "ResponseMetadata": {"HTTPStatusCode": 403},
                },
                "GetFoundationModelAvailability",
            )
        return {
            "authorizationStatus": "AUTHORIZED",
            "entitlementAvailability": "AVAILABLE",
            "regionAvailability": "AVAILABLE",
        }

    async def list_inference_profiles(self, **_kwargs) -> dict:
        return {
            "inferenceProfileSummaries": [
                {
                    "inferenceProfileId": "us.anthropic.claude-3-sonnet",
                    "inferenceProfileName": "US Claude Sonnet",
                    "status": "ACTIVE",
                    "type": "SYSTEM_DEFINED",
                },
                {
                    "inferenceProfileId": "global.anthropic.claude-3-sonnet",
                    "inferenceProfileName": "Global Claude Sonnet",
                    "status": "ACTIVE",
                    "type": "SYSTEM_DEFINED",
                },
                {
                    "inferenceProfileId": _APPLICATION_PROFILE_ID,
                    "inferenceProfileName": "Regulated application profile",
                    "status": "ACTIVE",
                    "type": "APPLICATION",
                },
            ]
        }


class _ThrottledAvailabilityClient(_RuntimeClient):
    async def get_foundation_model_availability(self, *, modelId: str) -> dict:
        if modelId.endswith("haiku"):
            raise ClientError(
                {
                    "Error": {"Code": "ThrottlingException"},
                    "ResponseMetadata": {"HTTPStatusCode": 429},
                },
                "GetFoundationModelAvailability",
            )
        return await super().get_foundation_model_availability(modelId=modelId)


class _BuggyAvailabilityClient(_RuntimeClient):
    async def get_foundation_model_availability(self, *, modelId: str) -> dict:
        if modelId.endswith("haiku"):
            raise KeyError("modelArn")
        return await super().get_foundation_model_availability(modelId=modelId)


class _ConverseClient:
    def __init__(self, inference_response: dict[str, object]) -> None:
        self.inference_response = inference_response
        self.inference_request: dict[str, object] | None = None

    async def converse(self, **kwargs: object) -> dict[str, object]:
        self.inference_request = kwargs
        return self.inference_response


class _AutoOnlyConverseClient(_ConverseClient):
    """Rejects forced toolChoice the way Bedrock does for Claude Sonnet 5.5."""

    def __init__(self, inference_response: dict[str, object]) -> None:
        super().__init__(inference_response)
        self.tool_choices: list[object] = []

    async def converse(self, **kwargs: object) -> dict[str, object]:
        tool_config = kwargs["toolConfig"]
        assert isinstance(tool_config, dict)
        self.tool_choices.append(tool_config["toolChoice"])
        if "auto" not in tool_config["toolChoice"]:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationException",
                        "Message": (
                            "The model returned the following errors: tool_choice: "
                            'type "tool" and "any" are not supported for this model.'
                        ),
                    }
                },
                "Converse",
            )
        return await super().converse(**kwargs)


def _adapter() -> BedrockRuntimeAdapter:
    return BedrockRuntimeAdapter(
        config=EntmootConfig(aws_region="us-east-1"),
        region_scope="all-regions",
        regions=["us-east-1"],
    )


@pytest.mark.asyncio
async def test_discovery_classifies_access_and_declares_profile_routes() -> None:
    with patch.object(br, "aws_client", return_value=_ClientCM(_RuntimeClient())):
        models = await _adapter()._discover_region("us-east-1")
    by_id = {model.ref.model_id: model for model in models}

    sonnet = by_id["anthropic.claude-3-sonnet"]
    assert sonnet.availability == ModelAvailability.AVAILABLE
    assert sonnet.selectable is False
    assert sonnet.capabilities.tool_use is False
    assert (
        by_id["anthropic.claude-3-haiku"].availability == ModelAvailability.UNAUTHORIZED
    )
    assert by_id["anthropic.claude-3-haiku"].selectable is False
    profile = by_id["us.anthropic.claude-3-sonnet"]
    assert profile.source_type == "inference_profile"
    # The adapter declares routing on the ref — no shared-domain inference.
    assert profile.ref.routing_scope == ModelRoutingScope.CRIS
    assert profile.ref.geography == "us"
    assert profile.selectable is False
    assert profile.capabilities.chat is False
    assert "model test" in profile.disabled_reasons[0].lower()
    global_profile = by_id["global.anthropic.claude-3-sonnet"]
    assert global_profile.ref.routing_scope == ModelRoutingScope.CRIS
    assert global_profile.ref.geography == "global"
    application_profile = by_id[_APPLICATION_PROFILE_ID]
    assert (
        application_profile.ref.routing_scope == ModelRoutingScope.APPLICATION_PROFILE
    )
    assert application_profile.ref.geography is None


@pytest.mark.asyncio
async def test_discovery_isolates_a_throttled_availability_lookup() -> None:
    # A throttle/timeout on the availability probe is a genuine lookup failure:
    # inconclusive, not a verdict. Fail closed for this refresh but mark it so
    # the catalog merge can prefer a prior conclusive verdict.
    client = _ThrottledAvailabilityClient()
    with patch.object(br, "aws_client", return_value=_ClientCM(client)):
        models = await _adapter()._discover_region("us-east-1")

    by_id = {model.ref.model_id: model for model in models}
    sonnet = by_id["anthropic.claude-3-sonnet"]
    haiku = by_id["anthropic.claude-3-haiku"]
    assert sonnet.availability == ModelAvailability.AVAILABLE
    assert haiku.availability == ModelAvailability.UNAVAILABLE
    assert any("could not be verified" in reason for reason in haiku.disabled_reasons)
    # Inconclusive (lookup failed) is marked so the catalog merge can prefer a
    # prior conclusive verdict; a conclusive verdict never carries the marker.
    assert haiku.metadata[br.base.AVAILABILITY_UNVERIFIED] is True
    assert br.base.AVAILABILITY_UNVERIFIED not in sonnet.metadata


@pytest.mark.asyncio
async def test_discovery_propagates_an_unexpected_availability_error() -> None:
    # A non-boto error is a bug, not a per-model verdict: it must surface (and in
    # production fail the region visibly), never be masked as N models degraded
    # to "unavailable, unverified".
    client = _BuggyAvailabilityClient()
    with patch.object(br, "aws_client", return_value=_ClientCM(client)):
        with pytest.raises(KeyError):
            await _adapter()._discover_region("us-east-1")


@pytest.mark.parametrize(
    ("profile_id", "profile_type", "expected"),
    [
        (
            "us.anthropic.claude-3-sonnet",
            "SYSTEM_DEFINED",
            (ModelRoutingScope.CRIS, "us"),
        ),
        (
            "global.anthropic.claude-3-sonnet",
            "SYSTEM_DEFINED",
            (ModelRoutingScope.CRIS, "global"),
        ),
        (
            _APPLICATION_PROFILE_ID,
            "APPLICATION",
            (ModelRoutingScope.APPLICATION_PROFILE, None),
        ),
    ],
)
def test_infer_profile_route(
    profile_id: str,
    profile_type: str,
    expected: tuple[ModelRoutingScope, str | None],
) -> None:
    assert _infer_profile_route(profile_id, profile_type) == expected


_AUTHORIZED_AVAILABILITY = {
    "authorizationStatus": "AUTHORIZED",
    "entitlementAvailability": "AVAILABLE",
    "regionAvailability": "AVAILABLE",
}


def _legacy_summary() -> dict[str, object]:
    return {
        "modelId": "anthropic.claude-2",
        "modelName": "Claude 2",
        "providerName": "Anthropic",
        "inputModalities": ["TEXT"],
        "outputModalities": ["TEXT"],
        "responseStreamingSupported": True,
        "modelLifecycle": {"status": "LEGACY"},
    }


def test_legacy_lifecycle_surfaces_as_legacy_not_unavailable() -> None:
    model = _adapter()._runtime_model_from_summary(
        _legacy_summary(),
        region="us-east-1",
        observed_at=datetime.now(UTC),
        availability=dict(_AUTHORIZED_AVAILABILITY),
        availability_error=None,
    )
    assert model.availability == ModelAvailability.LEGACY
    # Aging out is surfaced distinctly but a legacy model is not selectable.
    assert model.selectable is False
    assert any("legacy" in reason.lower() for reason in model.disabled_reasons)


def test_legacy_lifecycle_does_not_override_a_more_severe_finding() -> None:
    model = _adapter()._runtime_model_from_summary(
        _legacy_summary(),
        region="us-east-1",
        observed_at=datetime.now(UTC),
        availability={"authorizationStatus": "NOT_AUTHORIZED"},
        availability_error=None,
    )
    # Unauthorized outranks legacy; the legacy note is still recorded.
    assert model.availability == ModelAvailability.UNAUTHORIZED
    assert model.selectable is False
    assert any("legacy" in reason.lower() for reason in model.disabled_reasons)


@pytest.mark.asyncio
async def test_probe_accepts_the_named_tool_call() -> None:
    client = _ConverseClient({
        "output": {
            "message": {"content": [{"toolUse": {"name": "fangorn_capability_probe"}}]}
        }
    })
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="runtime-model",
        region="us-east-1",
    )

    with patch.object(br, "aws_client", return_value=_ClientCM(client)):
        await _adapter().probe_model(ref)

    assert client.inference_request is not None
    assert client.inference_request["modelId"] == "runtime-model"
    tool_config = client.inference_request["toolConfig"]
    assert isinstance(tool_config, dict)
    assert tool_config["toolChoice"] == {"tool": {"name": "fangorn_capability_probe"}}


@pytest.mark.asyncio
async def test_probe_retries_with_auto_when_forced_tool_choice_is_rejected() -> None:
    client = _AutoOnlyConverseClient({
        "output": {
            "message": {"content": [{"toolUse": {"name": "fangorn_capability_probe"}}]}
        }
    })
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="us.anthropic.claude-sonnet-5-5",
        region="us-east-1",
    )

    with patch.object(br, "aws_client", return_value=_ClientCM(client)):
        await _adapter().probe_model(ref)

    assert client.tool_choices == [
        {"tool": {"name": "fangorn_capability_probe"}},
        {"auto": {}},
    ]


@pytest.mark.asyncio
async def test_probe_auto_retry_still_requires_the_named_tool_call() -> None:
    client = _AutoOnlyConverseClient({
        "output": {"message": {"content": [{"text": "no tool"}]}},
        "stopReason": "end_turn",
    })
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="us.anthropic.claude-sonnet-5-5",
        region="us-east-1",
    )

    with (
        patch.object(br, "aws_client", return_value=_ClientCM(client)),
        pytest.raises(br.base.ModelToolProbeError),
    ):
        await _adapter().probe_model(ref)


@pytest.mark.asyncio
async def test_probe_does_not_retry_other_validation_errors() -> None:
    class _RejectingClient(_ConverseClient):
        calls = 0

        async def converse(self, **kwargs: object) -> dict[str, object]:
            _RejectingClient.calls += 1
            raise ClientError(
                {"Error": {"Code": "ValidationException", "Message": "bad schema"}},
                "Converse",
            )

    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="runtime-model",
        region="us-east-1",
    )

    with (
        patch.object(br, "aws_client", return_value=_ClientCM(_RejectingClient({}))),
        pytest.raises(ClientError),
    ):
        await _adapter().probe_model(ref)

    assert _RejectingClient.calls == 1


@pytest.mark.asyncio
async def test_probe_omits_temperature_from_inference_config() -> None:
    # OpenAI reasoning-style models on Bedrock reject a temperature field, so
    # the tool-acceptance probe must not send one — it only bounds maxTokens.
    client = _ConverseClient({
        "output": {
            "message": {"content": [{"toolUse": {"name": "fangorn_capability_probe"}}]}
        }
    })
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="runtime-model",
        region="us-east-1",
    )

    with patch.object(br, "aws_client", return_value=_ClientCM(client)):
        await _adapter().probe_model(ref)

    assert client.inference_request is not None
    inference_config = client.inference_request["inferenceConfig"]
    assert isinstance(inference_config, dict)
    assert "temperature" not in inference_config
    assert inference_config == {"maxTokens": br.base.MODEL_TEST_MAX_TOKENS}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        [{"text": "I cannot call tools"}],
        [{"toolUse": {"name": "different_tool"}}],
    ],
)
async def test_probe_rejects_responses_without_the_named_tool(
    content: list[dict[str, object]],
) -> None:
    client = _ConverseClient({"output": {"message": {"content": content}}})
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="runtime-model",
        region="us-east-1",
    )

    with (
        patch.object(br, "aws_client", return_value=_ClientCM(client)),
        pytest.raises(RuntimeError, match="did not invoke the required tool"),
    ):
        await _adapter().probe_model(ref)


@pytest.mark.asyncio
async def test_probe_truncation_is_inconclusive_not_a_refusal() -> None:
    # A Converse turn that hit maxTokens before the tool call is not a refusal —
    # it must not durably mark the model (the path most non-Mantle models take).
    client = _ConverseClient({
        "stopReason": "max_tokens",
        "output": {"message": {"content": []}},
    })
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="runtime-model",
        region="us-east-1",
    )

    with (
        patch.object(br, "aws_client", return_value=_ClientCM(client)),
        pytest.raises(br.base.ModelProbeInconclusive),
    ):
        await _adapter().probe_model(ref)


@pytest.mark.asyncio
async def test_probe_without_tool_and_a_normal_stop_reason_is_a_refusal() -> None:
    # The other polarity: a completed turn (end_turn) without the tool call is a
    # genuine refusal, not inconclusive.
    client = _ConverseClient({
        "stopReason": "end_turn",
        "output": {"message": {"content": []}},
    })
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="runtime-model",
        region="us-east-1",
    )

    with (
        patch.object(br, "aws_client", return_value=_ClientCM(client)),
        pytest.raises(br.base.ModelToolProbeError),
    ):
        await _adapter().probe_model(ref)


def test_boto_model_config_carries_timeouts_and_retries() -> None:
    adapter = BedrockRuntimeAdapter(
        config=EntmootConfig(
            bedrock_read_timeout=600,
            bedrock_connect_timeout=30,
            bedrock_max_retries=3,
        ),
    )
    boto_cfg = adapter._model_config
    assert boto_cfg.read_timeout == 600
    assert boto_cfg.connect_timeout == 30
    assert boto_cfg.retries["max_attempts"] == 3
    assert boto_cfg.retries["mode"] == "adaptive"


def _runtime_ref() -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="us.anthropic.claude-sonnet-4-5",
        region="us-east-1",
    )


def test_created_model_receives_config_and_max_tokens() -> None:
    adapter = BedrockRuntimeAdapter(
        config=EntmootConfig(bedrock_max_tokens=64000, bedrock_read_timeout=600),
    )
    with patch.object(br, "ValidatedBedrockModel") as MockModel:
        adapter.create_model(_runtime_ref())
    kwargs = MockModel.call_args.kwargs
    assert kwargs["model_id"] == "us.anthropic.claude-sonnet-4-5"
    assert kwargs["max_tokens"] == 64000
    assert kwargs["boto_client_config"] is adapter._model_config
    assert kwargs["boto_client_config"].read_timeout == 600


def test_prompt_caching_wired_when_enabled() -> None:
    adapter = BedrockRuntimeAdapter(
        config=EntmootConfig(bedrock_prompt_caching=True),
    )
    with patch.object(br, "ValidatedBedrockModel") as MockModel:
        adapter.create_model(_runtime_ref())
    kwargs = MockModel.call_args.kwargs
    assert isinstance(kwargs["cache_config"], CacheConfig)
    assert kwargs["cache_config"].strategy == "auto"
    assert kwargs["cache_tools"] == "default"


@pytest.mark.parametrize(
    ("model_id", "has_tool_cache_point"),
    [
        ("us.anthropic.claude-sonnet-4-6", True),
        ("us.xai.grok-4.6", False),
        ("us.openai.gpt-oss-120b-1:0", False),
    ],
)
def test_tool_cache_point_only_for_cache_capable_models(
    model_id: str, has_tool_cache_point: bool
) -> None:
    session = MagicMock()
    session.region_name = "us-west-2"
    session.client.return_value.meta.region_name = "us-west-2"
    model = br.ValidatedBedrockModel(
        boto_session=session,
        model_id=model_id,
        cache_config=CacheConfig(strategy="auto"),
        cache_tools="default",
    )
    tool_spec = {
        "name": "probe",
        "description": "probe",
        "inputSchema": {"json": {"type": "object", "properties": {}}},
    }

    request = model.format_request(
        [{"role": "user", "content": [{"text": "hi"}]}],
        tool_specs=[tool_spec],
        system_prompt_content=[{"text": "system"}],
    )

    tools = request["toolConfig"]["tools"]
    assert any("cachePoint" in t for t in tools) is has_tool_cache_point
    assert any("cachePoint" in b for b in request["system"]) is has_tool_cache_point


def test_prompt_caching_omitted_when_disabled() -> None:
    adapter = BedrockRuntimeAdapter(
        config=EntmootConfig(bedrock_prompt_caching=False),
    )
    with patch.object(br, "ValidatedBedrockModel") as MockModel:
        adapter.create_model(_runtime_ref())
    kwargs = MockModel.call_args.kwargs
    assert "cache_config" not in kwargs
    assert "cache_tools" not in kwargs


@pytest.mark.parametrize(
    "error",
    [
        ClientError(
            {
                "Error": {"Code": "AccessDeniedException"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
            "Converse",
        ),
        ClientError(
            {
                "Error": {"Code": "ResourceNotFoundException"},
                "ResponseMetadata": {"HTTPStatusCode": 404},
            },
            "Converse",
        ),
        ClientError(
            {
                "Error": {"Code": "ModelNotReadyException"},
                "ResponseMetadata": {"HTTPStatusCode": 400},
            },
            "Converse",
        ),
        ConnectTimeoutError(endpoint_url="https://bedrock.example"),
        EndpointConnectionError(endpoint_url="https://bedrock.example"),
        ModelThrottledException("throttled after retries"),
    ],
)
def test_is_candidate_failure_true_for_per_candidate_permanent(
    error: Exception,
) -> None:
    assert _adapter().is_candidate_failure(error) is True


@pytest.mark.parametrize(
    "error",
    [
        ClientError(
            {
                "Error": {"Code": "ThrottlingException"},
                "ResponseMetadata": {"HTTPStatusCode": 429},
            },
            "Converse",
        ),
        ClientError(
            {
                "Error": {"Code": "ServiceUnavailableException"},
                "ResponseMetadata": {"HTTPStatusCode": 503},
            },
            "Converse",
        ),
        ClientError(
            {
                "Error": {"Code": "InternalServerException"},
                "ResponseMetadata": {"HTTPStatusCode": 500},
            },
            "Converse",
        ),
        ValueError("invalid request"),
    ],
)
def test_is_candidate_failure_false_for_transient_or_unrelated(
    error: Exception,
) -> None:
    # Transient throttling/5xx are boto's adaptive-retry job, not routing's.
    assert _adapter().is_candidate_failure(error) is False

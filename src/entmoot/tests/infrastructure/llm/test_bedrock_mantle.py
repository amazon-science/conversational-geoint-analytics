"""Bedrock Mantle adapter: discovery, probe, model build, candidate failures."""

import socket
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai
import pytest
from openai.types import Model
from openai.types.responses import ResponseFunctionToolCall

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import LLMProvider, ModelRef
from fangorn.entmoot.infrastructure.llm import bedrock_mantle as bm
from fangorn.entmoot.infrastructure.llm.aws import CatalogSourceUnavailable
from fangorn.entmoot.infrastructure.llm.bedrock_mantle import BedrockMantleAdapter


class _CatalogClient:
    """Fake ``openai.AsyncOpenAI`` exposing ``models.list()`` as the SDK does."""

    def __init__(
        self, *, data: list[Model] | None = None, error: Exception | None = None
    ) -> None:
        self._data = data or []
        self._error = error
        self.models = SimpleNamespace(list=self._list)

    async def __aenter__(self) -> "_CatalogClient":
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def _list(self) -> SimpleNamespace:
        if self._error is not None:
            raise self._error
        return SimpleNamespace(data=self._data)


class _MantleProbeClient:
    def __init__(self, output: list[object]) -> None:
        self.output = output
        self.responses = self
        self.request: dict[str, object] | None = None

    async def __aenter__(self) -> "_MantleProbeClient":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def create(self, **kwargs: object) -> SimpleNamespace:
        self.request = kwargs
        return SimpleNamespace(output=self.output)


def _adapter(*, regions: list[str] | None = None) -> BedrockMantleAdapter:
    return BedrockMantleAdapter(
        config=EntmootConfig(aws_region="us-east-1"),
        region_scope="all-regions",
        regions=regions or ["us-east-1"],
    )


def _use_catalog(monkeypatch: pytest.MonkeyPatch, client: _CatalogClient) -> None:
    """Route the OpenAI list-models client through the fake catalog."""
    monkeypatch.setattr(bm, "resolve_bedrock_client_args", lambda *_a, **_k: {})
    monkeypatch.setattr(bm.openai, "AsyncOpenAI", lambda **_k: client)


def _dns_connection_error(region: str) -> openai.APIConnectionError:
    request = httpx.Request("GET", f"https://bedrock-mantle.{region}.api.aws/v1/models")
    gai = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    connect = httpx.ConnectError("name resolution failed", request=request)
    connect.__cause__ = gai
    error = openai.APIConnectionError(request=request)
    error.__cause__ = connect
    return error


def _api_status_error(status: int) -> openai.APIStatusError:
    request = httpx.Request("GET", "https://mantle.example")
    response = httpx.Response(status, request=request)
    return openai.APIStatusError("boom", response=response, body=None)


@pytest.mark.asyncio
async def test_discovery_parses_openai_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Model(
        id="openai.gpt-5.test",
        created=0,
        object="model",
        owned_by="OpenAI",
        capabilities={"streaming": True, "tool_use": True},
    )
    _use_catalog(monkeypatch, _CatalogClient(data=[model]))

    models = await _adapter()._discover_region("us-east-1")

    assert len(models) == 1
    discovered = models[0]
    assert discovered.ref.provider == LLMProvider.BEDROCK_MANTLE
    assert discovered.ref.model_id == "openai.gpt-5.test"
    assert discovered.provider_name == "OpenAI"
    # Mantle's extra (non-OpenAI-schema) fields survive via ``model_dump()``.
    assert discovered.metadata["capabilities"] == {"streaming": True, "tool_use": True}


@pytest.mark.asyncio
async def test_list_catalog_translates_dns_failure_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_catalog(monkeypatch, _CatalogClient(error=_dns_connection_error("us-west-1")))

    with pytest.raises(CatalogSourceUnavailable, match="not offered in us-west-1"):
        await _adapter()._list_catalog("us-west-1")


@pytest.mark.asyncio
async def test_list_catalog_translates_404_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_catalog(monkeypatch, _CatalogClient(error=_api_status_error(404)))

    with pytest.raises(CatalogSourceUnavailable, match="catalog is not offered"):
        await _adapter()._list_catalog("eu-west-1")


@pytest.mark.asyncio
async def test_discover_reports_genuine_catalog_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_catalog(monkeypatch, _CatalogClient(error=_api_status_error(503)))

    result = await _adapter().discover()

    assert result.errors == {"us-east-1": "HTTP 503 from provider catalog"}


def _probe(
    monkeypatch: pytest.MonkeyPatch, output: list[object]
) -> tuple[BedrockMantleAdapter, _MantleProbeClient, ModelRef]:
    client = _MantleProbeClient(output)
    monkeypatch.setattr(bm, "resolve_bedrock_client_args", lambda *_a, **_k: {})
    monkeypatch.setattr(bm.openai, "AsyncOpenAI", lambda **_k: client)
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE,
        model_id="mantle-model",
        region="us-east-1",
    )
    return _adapter(), client, ref


@pytest.mark.asyncio
async def test_probe_accepts_the_named_function_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call = ResponseFunctionToolCall(
        arguments="{}",
        call_id="probe-call",
        name="fangorn_capability_probe",
        type="function_call",
    )
    adapter, client, ref = _probe(monkeypatch, [call])

    await adapter.probe_model(ref)

    assert client.request is not None
    assert client.request["tool_choice"] == "required"
    assert client.request["max_output_tokens"] == bm.base.MODEL_TEST_MAX_TOKENS


@pytest.mark.asyncio
async def test_probe_rejects_a_response_without_the_named_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _client, ref = _probe(monkeypatch, [])

    with pytest.raises(RuntimeError, match="did not invoke the required tool"):
        await adapter.probe_model(ref)


def _mantle_ref(*, project_id: str | None = None) -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE,
        model_id="openai.gpt-5.test",
        region="us-west-2",
        project_id=project_id,
    )


def test_created_model_receives_config_and_project_header() -> None:
    adapter = BedrockMantleAdapter(config=EntmootConfig(bedrock_max_tokens=4096))

    with patch.object(bm, "_ContextStatusReframingResponsesModel") as mock_model:
        created = adapter.create_model(_mantle_ref(project_id="project-123"))

    assert created is mock_model.return_value
    assert mock_model.call_args.kwargs == {
        "client_args": {
            "default_headers": {"x-amzn-bedrock-project-id": "project-123"}
        },
        "bedrock_mantle_config": {"region": "us-west-2"},
        "model_id": "openai.gpt-5.test",
        "stateful": False,
        "params": {"max_output_tokens": 4096},
    }


def test_created_model_omits_project_header_when_absent() -> None:
    adapter = _adapter()

    with patch.object(bm, "_ContextStatusReframingResponsesModel") as mock_model:
        adapter.create_model(_mantle_ref())

    assert mock_model.call_args.kwargs["client_args"] == {}


@pytest.mark.parametrize(
    "error",
    [
        openai.APIConnectionError(
            request=httpx.Request("POST", "https://mantle.example")
        ),
        httpx.ConnectError(
            "connect failed",
            request=httpx.Request("POST", "https://mantle.example"),
        ),
        _api_status_error(401),
        _api_status_error(404),
    ],
)
def test_is_candidate_failure_true(error: Exception) -> None:
    assert _adapter().is_candidate_failure(error) is True


@pytest.mark.parametrize("error", [_api_status_error(500), ValueError("bad")])
def test_is_candidate_failure_false(error: Exception) -> None:
    assert _adapter().is_candidate_failure(error) is False


# --- Surface detection: probe picks Responses vs Chat Completions ------------

_RESPONSES_UNSUPPORTED = "The model does not support the '/v1/responses' API"
_TOOL_CHOICE_REQUIRED_UNSUPPORTED = (
    "The model does not support tool_choice 'required' for /v1/responses API. "
    'Supported options: ["auto"]'
)


def _validation_error(status: int, message: str) -> openai.APIStatusError:
    """A status error with the FLAT error body Mantle actually returns.

    Mantle puts the fields at the top level ({"code", "message", "type"}), not
    nested under "error" — the shape a live probe exposed. Tests use it so the
    surface classifiers are exercised against reality, not the classic OpenAI
    envelope.
    """
    request = httpx.Request("POST", "https://mantle.example")
    response = httpx.Response(status, request=request)
    return openai.APIStatusError(
        message,
        response=response,
        body={"code": "validation_error", "message": message, "type": "invalid"},
    )


def _responses_tool_call() -> SimpleNamespace:
    call = ResponseFunctionToolCall(
        arguments="{}",
        call_id="probe-call",
        name=bm.base.TOOL_PROBE_NAME,
        type="function_call",
    )
    return SimpleNamespace(output=[call], incomplete_details=None)


def _responses_truncated() -> SimpleNamespace:
    return SimpleNamespace(
        output=[], incomplete_details=SimpleNamespace(reason="max_output_tokens")
    )


def _chat_result(tool_name: str | None, finish_reason: str = "stop") -> SimpleNamespace:
    tool_calls = (
        [SimpleNamespace(function=SimpleNamespace(name=tool_name))]
        if tool_name is not None
        else None
    )
    message = SimpleNamespace(tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)]
    )


class _SurfaceProbeClient:
    """Fake OpenAI client serving both ``responses`` and ``chat.completions``.

    Each surface pops the next item from its result list on ``create`` — an
    ``Exception`` is raised, anything else is returned — so a required→auto
    retry (two ``async with`` blocks) is modeled by two list entries. The
    ``tool_choice`` of every call is recorded for assertions.
    """

    def __init__(
        self,
        *,
        responses: list[object] | None = None,
        chat: list[object] | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._chat = list(chat or [])
        self.responses_tool_choices: list[object] = []
        self.chat_tool_choices: list[object] = []
        self.responses = SimpleNamespace(create=self._responses_create)
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._chat_create)
        )

    async def __aenter__(self) -> "_SurfaceProbeClient":
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def _responses_create(self, **kwargs: object) -> object:
        self.responses_tool_choices.append(kwargs.get("tool_choice"))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def _chat_create(self, **kwargs: object) -> object:
        self.chat_tool_choices.append(kwargs.get("tool_choice"))
        item = self._chat.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _use_probe(
    monkeypatch: pytest.MonkeyPatch, client: _SurfaceProbeClient
) -> ModelRef:
    monkeypatch.setattr(bm, "resolve_bedrock_client_args", lambda *_a, **_k: {})
    monkeypatch.setattr(bm.openai, "AsyncOpenAI", lambda **_k: client)
    return ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE, model_id="mantle-model", region="us-east-1"
    )


@pytest.mark.asyncio
async def test_probe_returns_responses_surface_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _SurfaceProbeClient(responses=[_responses_tool_call()])
    ref = _use_probe(monkeypatch, client)

    surface = await _adapter().probe_model(ref)

    assert surface == bm.MantleApiSurface.RESPONSES
    assert client.responses_tool_choices == ["required"]
    assert client.chat_tool_choices == []  # chat never touched


@pytest.mark.asyncio
async def test_probe_retries_auto_when_required_rejected_on_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A model that only permits tool_choice "auto" is verified, not failed.
    client = _SurfaceProbeClient(
        responses=[
            _validation_error(400, _TOOL_CHOICE_REQUIRED_UNSUPPORTED),
            _responses_tool_call(),
        ]
    )
    ref = _use_probe(monkeypatch, client)

    surface = await _adapter().probe_model(ref)

    assert surface == bm.MantleApiSurface.RESPONSES
    assert client.responses_tool_choices == ["required", "auto"]


@pytest.mark.asyncio
async def test_probe_falls_back_to_chat_completions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Responses-API-unsupported models are probed on Chat Completions instead.
    client = _SurfaceProbeClient(
        responses=[_validation_error(400, _RESPONSES_UNSUPPORTED)],
        chat=[_chat_result(bm.base.TOOL_PROBE_NAME)],
    )
    ref = _use_probe(monkeypatch, client)

    surface = await _adapter().probe_model(ref)

    assert surface == bm.MantleApiSurface.CHAT_COMPLETIONS
    assert client.chat_tool_choices == ["required"]


@pytest.mark.asyncio
async def test_chat_completions_probe_retries_auto_when_required_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _SurfaceProbeClient(
        responses=[_validation_error(400, _RESPONSES_UNSUPPORTED)],
        chat=[
            _validation_error(400, _TOOL_CHOICE_REQUIRED_UNSUPPORTED),
            _chat_result(bm.base.TOOL_PROBE_NAME),
        ],
    )
    ref = _use_probe(monkeypatch, client)

    surface = await _adapter().probe_model(ref)

    assert surface == bm.MantleApiSurface.CHAT_COMPLETIONS
    assert client.chat_tool_choices == ["required", "auto"]


@pytest.mark.asyncio
async def test_chat_completions_probe_without_tool_call_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _SurfaceProbeClient(
        responses=[_validation_error(400, _RESPONSES_UNSUPPORTED)],
        chat=[_chat_result(None)],
    )
    ref = _use_probe(monkeypatch, client)

    with pytest.raises(bm.base.ModelToolProbeError, match="did not invoke"):
        await _adapter().probe_model(ref)


@pytest.mark.asyncio
async def test_responses_truncation_is_inconclusive_not_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A turn that hit the output-token budget before the tool call is not a
    # refusal — it must not be reported as "no tool support".
    client = _SurfaceProbeClient(responses=[_responses_truncated()])
    ref = _use_probe(monkeypatch, client)

    with pytest.raises(bm.base.ModelProbeInconclusive):
        await _adapter().probe_model(ref)


@pytest.mark.asyncio
async def test_chat_completions_truncation_is_inconclusive_not_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _SurfaceProbeClient(
        responses=[_validation_error(400, _RESPONSES_UNSUPPORTED)],
        chat=[_chat_result(None, finish_reason="length")],
    )
    ref = _use_probe(monkeypatch, client)

    with pytest.raises(bm.base.ModelProbeInconclusive):
        await _adapter().probe_model(ref)


@pytest.mark.asyncio
async def test_responses_probe_unrelated_400_is_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A 400 that is neither "responses unsupported" nor a tool_choice rejection
    # surfaces to the caller — never silently retried on Chat Completions.
    client = _SurfaceProbeClient(
        responses=[_validation_error(400, "some unrelated validation error")]
    )
    ref = _use_probe(monkeypatch, client)

    with pytest.raises(openai.APIStatusError):
        await _adapter().probe_model(ref)
    assert client.chat_tool_choices == []


def test_validation_classifiers() -> None:
    responses_unsupported = _openai_message(_RESPONSES_UNSUPPORTED)
    tool_choice_rejected = _openai_message(_TOOL_CHOICE_REQUIRED_UNSUPPORTED)

    assert bm._is_surface_unsupported(responses_unsupported, "/v1/responses")
    assert not bm._is_surface_unsupported(tool_choice_rejected, "/v1/responses")
    assert bm._is_tool_choice_required_unsupported(tool_choice_rejected)
    assert not bm._is_tool_choice_required_unsupported(responses_unsupported)


def _openai_message(message: str) -> str:
    return bm._openai_validation_message(_validation_error(400, message))


def test_validation_message_reads_both_flat_and_nested_bodies() -> None:
    # Mantle sends the fields flat; the classic OpenAI envelope nests them under
    # "error". A live probe proved Mantle uses the flat shape, so both must parse
    # or the surface classifiers go blind and the Chat Completions fallback never
    # fires.
    request = httpx.Request("POST", "https://mantle.example")
    response = httpx.Response(400, request=request)
    flat = openai.APIStatusError(
        "x", response=response, body={"message": "FLAT detail", "code": "e"}
    )
    nested = openai.APIStatusError(
        "x", response=response, body={"error": {"message": "NESTED detail"}}
    )

    assert bm._openai_validation_message(flat) == "flat detail"
    assert bm._openai_validation_message(nested) == "nested detail"


def test_create_model_builds_chat_completions_model() -> None:
    adapter = BedrockMantleAdapter(config=EntmootConfig(bedrock_max_tokens=2048))
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE,
        model_id="qwen.q3",
        region="us-west-2",
        api_surface=bm.MantleApiSurface.CHAT_COMPLETIONS,
    )

    with patch.object(bm, "_ContextStatusReframingChatModel") as chat_model:
        created = adapter.create_model(ref)

    assert created is chat_model.return_value
    assert chat_model.call_args.kwargs == {
        "client_args": {},
        "bedrock_mantle_config": {"region": "us-west-2"},
        "model_id": "qwen.q3",
        "params": {"max_tokens": 2048},
    }


def test_create_model_defaults_to_responses_when_surface_unknown() -> None:
    adapter = _adapter()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE, model_id="openai.g5", region="us-east-1"
    )

    with patch.object(bm, "_ContextStatusReframingResponsesModel") as responses_model:
        created = adapter.create_model(ref)  # no api_surface

    assert created is responses_model.return_value
    assert responses_model.call_args.kwargs["model_id"] == "openai.g5"
    assert "max_output_tokens" in responses_model.call_args.kwargs["params"]


def test_probe_client_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    # max_retries=0 is what actually bounds the inline probe; timeout alone is
    # per-attempt. Pin both against the heartwood tier so neither silently
    # regresses (the surface fakes discard client kwargs).
    captured: dict[str, object] = {}

    def _fake_client(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(bm, "resolve_bedrock_client_args", lambda *_a, **_k: {})
    monkeypatch.setattr(bm.openai, "AsyncOpenAI", _fake_client)
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE, model_id="m", region="us-east-1"
    )

    bm._ResponsesSurface()._client(ref, {})

    assert captured["max_retries"] == 0
    assert captured["timeout"] == bm.TIMEOUTS.external_request


@pytest.mark.asyncio
async def test_mantle_model_reframes_context_status_before_streaming(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The #771 reframe applies on the Mantle path too: a <context-status> block
    riding a tool-result carrier is relabeled before super().stream sees it, so a
    Mantle-routed continuation does not collapse the way an un-reframed one does."""
    captured: dict = {}

    async def fake_super_stream(self, messages, *a, **k):  # noqa: ANN001
        captured["messages"] = messages
        return
        yield  # makes this an async generator (unreachable)

    # No-op init + fake parent stream: no network, no client construction.
    monkeypatch.setattr(bm.OpenAIResponsesModel, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(bm.OpenAIResponsesModel, "stream", fake_super_stream)

    model = bm._ContextStatusReframingResponsesModel()
    tag = "<context-status>tokens: 9</context-status>"
    messages = [
        {
            "role": "assistant",
            "content": [{"toolUse": {"toolUseId": "t", "name": "s", "input": {}}}],
        },
        {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "t",
                        "content": [{"text": "1"}],
                        "status": "success",
                    }
                },
                {"text": tag},
            ],
        },
    ]

    async for _ in model.stream(messages):
        pass

    reframed = captured["messages"][1]["content"][1]["text"]
    assert reframed != tag and tag.strip("\n") in reframed  # relabeled, not deleted
    assert messages[1]["content"][1]["text"] == tag  # input untouched


def test_mantle_chat_completions_model_reframes_context_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reframe also reaches the Chat Completions surface. OpenAIModel exposes
    format_request (serving both stream and structured_output), so the block
    riding a tool-result carrier is relabeled before the parent formats the
    request, and the caller's message list is left untouched."""
    captured: dict = {}

    def fake_super_format(self, messages, *a, **k):  # noqa: ANN001
        captured["messages"] = messages
        return {"formatted": True}

    # No-op init + fake parent format_request: no network, no client construction.
    monkeypatch.setattr(bm.OpenAIModel, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(bm.OpenAIModel, "format_request", fake_super_format)

    model = bm._ContextStatusReframingChatModel()
    tag = "<context-status>tokens: 9</context-status>"
    messages = [
        {
            "role": "assistant",
            "content": [{"toolUse": {"toolUseId": "t", "name": "s", "input": {}}}],
        },
        {
            "role": "user",
            "content": [
                {
                    "toolResult": {
                        "toolUseId": "t",
                        "content": [{"text": "1"}],
                        "status": "success",
                    }
                },
                {"text": tag},
            ],
        },
    ]

    result = model.format_request(messages)

    assert result == {"formatted": True}
    reframed = captured["messages"][1]["content"][1]["text"]
    assert reframed != tag and tag.strip("\n") in reframed  # relabeled, not deleted
    assert messages[1]["content"][1]["text"] == tag  # input untouched

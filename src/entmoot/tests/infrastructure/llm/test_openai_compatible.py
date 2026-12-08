"""OpenAI-compatible adapter: discovery, probe, model build, TLS, failures."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai
import pytest

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import (
    OPENAI_COMPATIBLE_REGION,
    LLMProvider,
    ModelAvailability,
    ModelRef,
    OpenAIGatewayConfig,
)
from fangorn.entmoot.infrastructure.llm import openai_compatible as oc
from fangorn.entmoot.infrastructure.llm.base import TOOL_CAPABILITY_UNVERIFIED
from fangorn.entmoot.infrastructure.llm.openai_compatible import OpenAICompatibleAdapter


class _Model:
    """Minimal stand-in for an ``openai.types.Model`` row.

    The adapter calls ``model.model_dump()`` on each listed model, so the fake
    only needs that method returning the raw dict the gateway would send.
    """

    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def model_dump(self) -> dict[str, object]:
        return dict(self._payload)


class _CatalogClient:
    """Fake ``openai.AsyncOpenAI`` exposing ``models.list()`` as the SDK does."""

    def __init__(
        self, *, data: list[_Model] | None = None, error: Exception | None = None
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


class _ProbeClient:
    """Fake client exposing ``chat.completions.create`` as the SDK does."""

    def __init__(
        self, tool_calls: list[object], *, finish_reason: str | None = None
    ) -> None:
        message = SimpleNamespace(tool_calls=tool_calls)
        self._response = SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason=finish_reason)]
        )
        self.request: dict[str, object] | None = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def __aenter__(self) -> "_ProbeClient":
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def _create(self, **kwargs: object) -> SimpleNamespace:
        self.request = kwargs
        return self._response


def _tool_call(name: str) -> SimpleNamespace:
    return SimpleNamespace(function=SimpleNamespace(name=name))


class _StreamChunk:
    """One streaming event shaped like an OpenAI chat.completion chunk."""

    def __init__(self, *, content: str | None, finish_reason: str | None) -> None:
        delta = SimpleNamespace(
            content=content, tool_calls=None, reasoning_content=None, reasoning=None
        )
        self.choices = [SimpleNamespace(delta=delta, finish_reason=finish_reason)]
        self.usage = None


class _StreamResponse:
    """Async-iterable streaming response returned by ``create(stream=True)``."""

    def __init__(self) -> None:
        self._chunks = [
            _StreamChunk(content="hi", finish_reason=None),
            _StreamChunk(content=None, finish_reason="stop"),
        ]

    def __aiter__(self) -> "_StreamResponse":
        self._it = iter(self._chunks)
        return self

    async def __anext__(self) -> _StreamChunk:
        try:
            return next(self._it)
        except StopIteration as stop:
            raise StopAsyncIteration from stop


class _StreamingClient:
    """Caller-owned ``AsyncOpenAI`` stand-in Strands drives via ``client=``.

    Exposes ``chat.completions.create`` returning a streaming response and
    records both the number of create calls and whether Strands ever closed it
    """

    def __init__(self) -> None:
        self.create_calls = 0
        self.closed = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **_kwargs: object) -> _StreamResponse:
        self.create_calls += 1
        return _StreamResponse()

    async def close(self) -> None:
        self.closed = True


def _adapter(**overrides: object) -> OpenAICompatibleAdapter:
    config = EntmootConfig(
        openai_base_url="https://gateway.example/v1",
        **overrides,
    )
    return OpenAICompatibleAdapter(config=config)


class _FakeSettingsStore:
    """Stand-in for ILLMSettingsStore exposing only the method the adapter uses."""

    def __init__(self, gateway: OpenAIGatewayConfig | None) -> None:
        self._gateway = gateway
        self.calls = 0

    async def get(self) -> SimpleNamespace:
        self.calls += 1
        return SimpleNamespace(openai_gateway=self._gateway)


def _use_client(monkeypatch: pytest.MonkeyPatch, client: object) -> None:
    monkeypatch.setattr(oc.openai, "AsyncOpenAI", lambda **_kwargs: client)


def _api_status_error(status: int) -> openai.APIStatusError:
    request = httpx.Request("GET", "https://gateway.example")
    response = httpx.Response(status, request=request)
    return openai.APIStatusError("boom", response=response, body=None)


# -- discovery --------------------------------------------------------------


@pytest.mark.asyncio
async def test_discover_is_inert_without_a_base_url() -> None:
    adapter = OpenAICompatibleAdapter(config=EntmootConfig())

    result = await adapter.discover()

    assert result.models == []
    assert result.errors == {}


@pytest.mark.asyncio
async def test_discover_advertises_configured_ids_without_a_network_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A configured id must not touch the gateway: fail loudly if it does.
    def _boom(**_kwargs: object) -> object:
        raise AssertionError("configured ids must not list the catalog")

    monkeypatch.setattr(oc.openai, "AsyncOpenAI", _boom)

    result = await _adapter(openai_model_ids="gemma-3-27b-it").discover()

    assert [model.ref.model_id for model in result.models] == ["gemma-3-27b-it"]
    model = result.models[0]
    assert model.ref.provider == LLMProvider.OPENAI_COMPATIBLE
    assert model.ref.region == OPENAI_COMPATIBLE_REGION
    assert model.selectable is True
    assert model.capabilities.tool_use is True
    assert model.availability == ModelAvailability.AVAILABLE


@pytest.mark.asyncio
async def test_discover_lists_catalog_when_no_ids_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _Model({
        "id": "gemma-3-27b-it",
        "owned_by": "local",
        "capabilities": ["tool_use", "streaming"],
    })
    _use_client(monkeypatch, _CatalogClient(data=[row]))

    result = await _adapter().discover()

    assert len(result.models) == 1
    model = result.models[0]
    assert model.ref.model_id == "gemma-3-27b-it"
    assert model.provider_name == "local"
    assert model.selectable is True
    assert model.capabilities.tool_use is True


@pytest.mark.asyncio
async def test_listed_model_without_tool_use_is_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _Model({"id": "plain-model", "capabilities": ["streaming"]})
    _use_client(monkeypatch, _CatalogClient(data=[row]))

    result = await _adapter().discover()

    model = result.models[0]
    assert model.selectable is False
    assert model.availability == ModelAvailability.UNSUPPORTED
    assert TOOL_CAPABILITY_UNVERIFIED in model.disabled_reasons


@pytest.mark.asyncio
async def test_discover_skips_rows_without_an_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        _Model({"owned_by": "local"}),
        _Model({"id": "keep", "capabilities": ["tool"]}),
    ]
    _use_client(monkeypatch, _CatalogClient(data=rows))

    result = await _adapter().discover()

    assert [model.ref.model_id for model in result.models] == ["keep"]


@pytest.mark.asyncio
async def test_discover_records_catalog_failure_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_client(monkeypatch, _CatalogClient(error=_api_status_error(503)))

    result = await _adapter().discover()

    assert result.models == []
    assert "catalog" in result.errors


@pytest.mark.asyncio
async def test_discover_logs_catalog_failure_as_a_warning_with_the_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A dead gateway leaves the agent with no model — this must be a warning
    # (not info) naming the failing endpoint.
    _use_client(monkeypatch, _CatalogClient(error=_api_status_error(503)))
    logged: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, message: str, **fields: object) -> None:
            logged.append((message, dict(fields)))

    monkeypatch.setattr(oc, "logger", _Logger())

    await _adapter().discover()

    assert len(logged) == 1
    message, fields = logged[0]
    assert message == "OpenAI-compatible catalog listing failed"
    assert fields["base_url"] == "https://gateway.example/v1"


@pytest.mark.asyncio
async def test_discover_sanitises_non_serialisable_gateway_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    row = _Model({
        "id": "gemma-3-27b-it",
        "capabilities": ["tool"],
        "created": created,
    })
    _use_client(monkeypatch, _CatalogClient(data=[row]))

    result = await _adapter().discover()

    metadata = result.models[0].metadata

    assert json.loads(json.dumps(metadata)) == metadata
    assert metadata["created"] == str(created)


# -- admin-stored gateway override ------------------------------------------


@pytest.mark.asyncio
async def test_stored_gateway_overrides_the_env_base_url_and_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(**_kwargs: object) -> object:
        raise AssertionError("configured ids must not list the catalog")

    monkeypatch.setattr(oc.openai, "AsyncOpenAI", _boom)
    store = _FakeSettingsStore(
        OpenAIGatewayConfig(
            base_url="https://admin-gateway.example/v1",
            model_ids=["admin-model"],
        )
    )
    config = EntmootConfig(
        openai_base_url="https://env-gateway.example/v1",
        openai_model_ids="env-model",
    )
    adapter = OpenAICompatibleAdapter(config=config, settings_store=store)

    result = await adapter.discover()

    assert [model.ref.model_id for model in result.models] == ["admin-model"]
    assert adapter._resolved_base_url() == "https://admin-gateway.example/v1"
    assert store.calls == 1


@pytest.mark.asyncio
async def test_refresh_overrides_populates_the_gateway_for_a_later_create_model() -> (
    None
):
    # The worker's path: it never calls discover()/probe_model(), so it calls
    # refresh_overrides() once before building a model. Without that, the
    # admin-stored gateway would never reach the worker's adapter and
    # create_model would fall back to env config.
    store = _FakeSettingsStore(
        OpenAIGatewayConfig(base_url="https://admin-gateway.example/v1")
    )
    adapter = OpenAICompatibleAdapter(
        config=EntmootConfig(openai_base_url="https://env-gateway.example/v1"),
        settings_store=store,
    )

    # Before any refresh, the adapter resolves to env config.
    assert adapter._resolved_base_url() == "https://env-gateway.example/v1"

    await adapter.refresh_overrides()

    assert adapter._resolved_base_url() == "https://admin-gateway.example/v1"


@pytest.mark.asyncio
async def test_no_stored_gateway_falls_back_to_env_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(**_kwargs: object) -> object:
        raise AssertionError("configured ids must not list the catalog")

    monkeypatch.setattr(oc.openai, "AsyncOpenAI", _boom)
    store = _FakeSettingsStore(None)
    adapter = OpenAICompatibleAdapter(
        config=EntmootConfig(
            openai_base_url="https://env-gateway.example/v1",
            openai_model_ids="env-model",
        ),
        settings_store=store,
    )

    result = await adapter.discover()

    assert [model.ref.model_id for model in result.models] == ["env-model"]


@pytest.mark.asyncio
async def test_no_settings_store_is_env_config_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Mirrors every composition root that never wires a store (and every
    # existing adapter test above): behavior is unchanged.
    adapter = _adapter(openai_model_ids="env-model")

    result = await adapter.discover()

    assert [model.ref.model_id for model in result.models] == ["env-model"]


@pytest.mark.asyncio
async def test_a_failed_settings_read_falls_back_to_the_last_known_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenStore:
        async def get(self) -> object:
            raise RuntimeError("db unreachable")

    adapter = OpenAICompatibleAdapter(
        config=EntmootConfig(
            openai_base_url="https://env-gateway.example/v1",
            openai_model_ids="env-model",
        ),
        settings_store=_BrokenStore(),
    )

    # A failed read must not raise discover() — it degrades to whatever is
    # already cached (nothing yet, so this falls through to env config).
    result = await adapter.discover()

    assert [model.ref.model_id for model in result.models] == ["env-model"]


def test_caller_owned_client_rebuilds_when_the_stored_base_url_changes() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem")

    with (
        patch.object(oc.httpx, "AsyncClient"),
        patch.object(
            oc.openai, "AsyncOpenAI", side_effect=lambda **_kwargs: object()
        ) as mock_openai,
    ):
        first = adapter._caller_owned_client()
        # Simulate a refreshed admin override pointing at a new gateway.
        adapter._gateway = OpenAIGatewayConfig(
            base_url="https://new-gateway.example/v1"
        )
        second = adapter._caller_owned_client()

    assert mock_openai.call_count == 2
    assert first is not second
    assert adapter._owned_client_base_url == "https://new-gateway.example/v1"


def test_caller_owned_client_is_reused_when_the_base_url_is_unchanged() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem")

    with (
        patch.object(oc.httpx, "AsyncClient"),
        patch.object(oc.openai, "AsyncOpenAI") as mock_openai,
    ):
        first = adapter._caller_owned_client()
        second = adapter._caller_owned_client()

    assert mock_openai.call_count == 1
    assert first is second


# -- probe ------------------------------------------------------------------


def _ref(model_id: str = "gemma-3-27b-it") -> ModelRef:
    return ModelRef(
        provider=LLMProvider.OPENAI_COMPATIBLE,
        model_id=model_id,
        region=OPENAI_COMPATIBLE_REGION,
    )


@pytest.mark.asyncio
async def test_probe_accepts_the_named_tool_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _ProbeClient([_tool_call(oc.base.TOOL_PROBE_NAME)])
    _use_client(monkeypatch, client)

    await _adapter().probe_model(_ref())

    assert client.request is not None
    assert client.request["tool_choice"] == "required"
    assert client.request["max_tokens"] == oc.base.MODEL_TEST_MAX_TOKENS
    assert client.request["model"] == "gemma-3-27b-it"


@pytest.mark.asyncio
async def test_probe_rejects_a_response_without_the_named_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_client(monkeypatch, _ProbeClient([]))

    with pytest.raises(oc.base.ModelToolProbeError, match="did not invoke"):
        await _adapter().probe_model(_ref())


@pytest.mark.asyncio
async def test_probe_ignores_a_differently_named_tool_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_client(monkeypatch, _ProbeClient([_tool_call("some_other_tool")]))

    with pytest.raises(oc.base.ModelToolProbeError):
        await _adapter().probe_model(_ref())


@pytest.mark.asyncio
async def test_probe_reports_truncation_as_inconclusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A small model can exhaust the 500-token probe budget before the forced
    # call — the budget, not the model, ends the turn.
    _use_client(monkeypatch, _ProbeClient([], finish_reason="length"))

    with pytest.raises(oc.base.ModelProbeInconclusive):
        await _adapter().probe_model(_ref())


@pytest.mark.asyncio
async def test_probe_without_a_call_and_not_truncated_is_a_durable_negative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No call and the turn ran to its own stop
    _use_client(monkeypatch, _ProbeClient([], finish_reason="stop"))

    with pytest.raises(oc.base.ModelToolProbeError, match="did not invoke"):
        await _adapter().probe_model(_ref())


# -- model construction -----------------------------------------------------


def test_create_model_without_tls_still_uses_the_caller_owned_client() -> None:
    # The chart's default shape (in-cluster LiteLLM, plain HTTP) must still
    # get connection reuse, not just the mTLS path.
    adapter = _adapter(openai_max_tokens=2048)
    sentinel_client = object()

    with (
        patch.object(oc.openai, "AsyncOpenAI", return_value=sentinel_client),
        patch.object(oc, "OpenAIModel") as mock_model,
    ):
        created = adapter.create_model(_ref())

    assert created is mock_model.return_value
    kwargs = mock_model.call_args.kwargs
    assert kwargs["client"] is sentinel_client
    assert kwargs["model_id"] == "gemma-3-27b-it"
    assert kwargs["params"] == {"max_tokens": 2048}
    # Strands rejects both client and client_args together.
    assert "client_args" not in kwargs


def test_create_model_with_tls_hands_strands_a_caller_owned_client() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem", openai_max_tokens=2048)
    sentinel_client = object()

    with (
        patch.object(oc.httpx, "AsyncClient"),
        patch.object(oc.openai, "AsyncOpenAI", return_value=sentinel_client),
        patch.object(oc, "OpenAIModel") as mock_model,
    ):
        adapter.create_model(_ref())

    kwargs = mock_model.call_args.kwargs
    assert kwargs["client"] is sentinel_client
    assert kwargs["model_id"] == "gemma-3-27b-it"
    assert kwargs["params"] == {"max_tokens": 2048}
    # The caller-owned path must NOT also pass client_args (Strands rejects both).
    assert "client_args" not in kwargs


def test_create_model_reuses_one_caller_owned_client_across_calls() -> None:
    # Built once, lazily, and cached — every create_model call for this
    # adapter yields the same client instance.
    adapter = _adapter()

    with (
        patch.object(oc.openai, "AsyncOpenAI") as mock_openai,
        patch.object(oc, "OpenAIModel") as mock_model,
    ):
        adapter.create_model(_ref())
        adapter.create_model(_ref("other-model"))

    # AsyncOpenAI (the caller-owned client) is constructed exactly once.
    assert mock_openai.call_count == 1
    first, second = mock_model.call_args_list
    assert first.kwargs["client"] is second.kwargs["client"]


@pytest.mark.asyncio
async def test_aclose_closes_the_caller_owned_client() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem")
    owned_client = _StreamingClient()

    with (
        patch.object(oc.httpx, "AsyncClient", return_value=object()),
        patch.object(oc.openai, "AsyncOpenAI", return_value=owned_client),
        patch.object(oc, "OpenAIModel"),
    ):
        adapter.create_model(_ref())

    await adapter.aclose()

    assert owned_client.closed is True
    # Idempotent: a second close does not blow up on the now-cleared state.
    await adapter.aclose()


@pytest.mark.asyncio
async def test_aclose_is_a_noop_when_create_model_was_never_called() -> None:
    # No caller-owned client was ever built — aclose must not raise regardless.
    await _adapter().aclose()


@pytest.mark.asyncio
async def test_streams_twice_through_one_created_model_without_closing_client() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem")
    owned_client = _StreamingClient()

    with (
        patch.object(oc.httpx, "AsyncClient", return_value=object()),
        patch.object(oc.openai, "AsyncOpenAI", return_value=owned_client),
    ):
        model = adapter.create_model(_ref())

    messages = [{"role": "user", "content": [{"text": "hello"}]}]

    first = [event async for event in model.stream(messages)]
    second = [event async for event in model.stream(messages)]

    # Both turns produced a stream (the second would raise on a closed client).
    assert first and second
    assert owned_client.create_calls == 2
    assert owned_client.closed is False
    # Closed only when the composition root drives aclose.
    await adapter.aclose()
    assert owned_client.closed is True


def test_client_args_use_placeholder_key_when_unset() -> None:
    args = _adapter()._client_args()

    assert args["api_key"] == oc._PLACEHOLDER_API_KEY
    assert "http_client" not in args


def test_client_args_carry_configured_api_key() -> None:
    args = _adapter(openai_api_key="secret-key")._client_args()

    assert args["api_key"] == "secret-key"


def test_client_args_default_to_the_inference_read_budget() -> None:
    adapter = _adapter(openai_read_timeout=600.0)

    args = adapter._client_args()

    assert args["timeout"].read == 600.0


def test_discovery_client_uses_the_short_catalog_read_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        oc.openai,
        "AsyncOpenAI",
        lambda **kwargs: captured.update(kwargs) or object(),
    )
    adapter = _adapter(openai_read_timeout=600.0, catalog_read_timeout=15)

    adapter._client()

    assert captured["timeout"].read == 15
    assert captured["max_retries"] == 0


def test_client_args_default_to_the_inference_connect_budget() -> None:
    adapter = _adapter(openai_connect_timeout=10.0)

    args = adapter._client_args()

    assert args["timeout"].connect == 10.0


def test_discovery_client_uses_the_short_catalog_connect_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        oc.openai,
        "AsyncOpenAI",
        lambda **kwargs: captured.update(kwargs) or object(),
    )
    adapter = _adapter(openai_connect_timeout=10.0, catalog_connect_timeout=5)

    adapter._client()

    assert captured["timeout"].connect == 5


def test_inference_client_still_uses_the_inference_connect_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Must not leak the other way: create_model's client keeps the inference
    # connect timeout, not the catalog's.
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        oc.openai,
        "AsyncOpenAI",
        lambda **kwargs: captured.update(kwargs) or object(),
    )
    adapter = _adapter(openai_connect_timeout=10.0, catalog_connect_timeout=5)

    adapter._caller_owned_client()

    assert captured["timeout"].connect == 10.0


# -- TLS / PKI wiring -------------------------------------------------------


def test_no_http_client_without_tls_material() -> None:
    assert _adapter()._build_http_client() is None


def test_http_client_uses_combined_client_cert() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem")

    with patch.object(oc.httpx, "AsyncClient") as mock_client:
        result = adapter._build_http_client()

    assert result is mock_client.return_value
    assert mock_client.call_args.kwargs["cert"] == "/certs/client.pem"
    assert "verify" not in mock_client.call_args.kwargs


def test_http_client_uses_separate_cert_and_key() -> None:
    adapter = _adapter(
        openai_client_cert="/certs/client.pem",
        openai_client_key="/certs/client.key",
    )

    with patch.object(oc.httpx, "AsyncClient") as mock_client:
        adapter._build_http_client()

    assert mock_client.call_args.kwargs["cert"] == (
        "/certs/client.pem",
        "/certs/client.key",
    )


def test_client_args_attach_http_client_when_tls_configured() -> None:
    adapter = _adapter(openai_client_cert="/certs/client.pem")

    with patch.object(oc.httpx, "AsyncClient") as mock_client:
        args = adapter._client_args()

    assert args["http_client"] is mock_client.return_value


# -- auth warning -----------------------------------------------------------


def test_auth_warning_is_none_without_a_base_url() -> None:
    # Inert Bedrock-only default: nothing configured, nothing to warn about.
    assert OpenAICompatibleAdapter(config=EntmootConfig()).auth_warning() is None


def test_auth_warning_fires_for_a_gateway_with_no_auth_material() -> None:
    warning = _adapter().auth_warning()

    assert warning is not None
    assert "neither an API key nor a client certificate" in warning


def test_auth_warning_is_silent_when_an_api_key_is_set() -> None:
    assert _adapter(openai_api_key="secret-key").auth_warning() is None


def test_auth_warning_is_silent_when_a_client_cert_is_set() -> None:
    # An mTLS-only gateway is a valid, intentional posture.
    assert _adapter(openai_client_cert="/certs/client.pem").auth_warning() is None


# -- error taxonomy ---------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        openai.APIConnectionError(
            request=httpx.Request("POST", "https://gateway.example")
        ),
        httpx.ConnectError(
            "connect failed",
            request=httpx.Request("POST", "https://gateway.example"),
        ),
        _api_status_error(401),
        _api_status_error(403),
        _api_status_error(404),
    ],
)
def test_is_candidate_failure_true(error: Exception) -> None:
    assert _adapter().is_candidate_failure(error) is True


@pytest.mark.parametrize("error", [_api_status_error(500), ValueError("bad")])
def test_is_candidate_failure_false(error: Exception) -> None:
    assert _adapter().is_candidate_failure(error) is False

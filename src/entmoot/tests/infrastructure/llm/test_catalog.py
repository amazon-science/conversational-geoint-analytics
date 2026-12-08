"""Provider-neutral model catalog: cache, refresh merge, verification, dedupe."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelRef,
)
from fangorn.entmoot.infrastructure.llm.base import (
    AVAILABILITY_UNVERIFIED,
    TOOL_CAPABILITY_UNVERIFIED,
    ModelProbeInconclusive,
    ModelToolProbeError,
    ProviderDiscovery,
)
from fangorn.entmoot.infrastructure.llm.catalog import ModelCatalogService


class _Session:
    def __init__(self, *, partition_name: str = "aws") -> None:
        self.partition_name = partition_name

    def get_partition_for_region(self, _region: str) -> str:
        return self.partition_name


class _FakeAdapter:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        discovery: ProviderDiscovery | None = None,
        discover_error: Exception | None = None,
        probe_error: Exception | None = None,
        probe_surface: str | None = None,
    ) -> None:
        self.provider = provider
        self._discovery = discovery or ProviderDiscovery()
        self._discover_error = discover_error
        self._probe_error = probe_error
        self._probe_surface = probe_surface
        self.discover_calls = 0
        self.probed: list[ModelRef] = []

    async def discover(self) -> ProviderDiscovery:
        self.discover_calls += 1
        if self._discover_error is not None:
            raise self._discover_error
        return self._discovery

    async def probe_model(self, ref: ModelRef) -> str | None:
        self.probed.append(ref)
        if self._probe_error is not None:
            raise self._probe_error
        return self._probe_surface

    def create_model(self, ref: ModelRef) -> object:
        return ("model", ref.key)

    def is_candidate_failure(self, _error: Exception) -> bool:
        return False


class _Store:
    """In-memory store whose ``update`` is atomic, like the row-locked Postgres one.

    ``update`` holds a store-wide lock across load → fn → save, so it serializes
    read-modify-writes from any number of service instances (replicas) sharing
    the store — the in-memory analogue of ``SELECT ... FOR UPDATE``.
    """

    def __init__(self) -> None:
        self.catalog: ModelCatalog | None = None
        self._row_lock = asyncio.Lock()

    async def load(self, _key: str) -> ModelCatalog | None:
        return self.catalog

    async def save(self, _key: str, catalog: ModelCatalog) -> None:
        self.catalog = catalog

    async def update(
        self,
        key: str,
        fn: Callable[[ModelCatalog | None], ModelCatalog | None],
    ) -> ModelCatalog | None:
        async with self._row_lock:
            updated = fn(await self.load(key))
            if updated is not None:
                await self.save(key, updated)
            return updated


class _ReadFailureStore(_Store):
    async def load(self, _key: str) -> ModelCatalog | None:
        raise RuntimeError("catalog read failed")


class _WriteFailureStore(_Store):
    async def save(self, _key: str, catalog: ModelCatalog) -> None:
        raise RuntimeError("catalog write failed")


def _service(
    *,
    store: _Store | None = None,
    adapters: dict[LLMProvider, _FakeAdapter] | None = None,
    session: _Session | None = None,
) -> ModelCatalogService:
    return ModelCatalogService(
        adapters=adapters
        or {LLMProvider.BEDROCK_RUNTIME: _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)},
        store=store,
        default_region="us-east-1",
        region_scope="all-regions",
        cache_freshness_seconds=900,
        boto_session=session or _Session(),
    )


def _mantle_model(model_id: str) -> DiscoveredModel:
    return DiscoveredModel(
        ref=ModelRef(
            provider=LLMProvider.BEDROCK_MANTLE,
            model_id=model_id,
            region="us-east-1",
        ),
        display_name=model_id,
        provider_name="Bedrock Mantle",
        source_type="mantle_model",
        capabilities=ModelCapabilities(
            chat=True, seads=True, streaming=True, tool_use=True
        ),
        availability=ModelAvailability.AVAILABLE,
        selectable=True,
        discovered_at=datetime.now(UTC),
    )


def _unverified_runtime(model_id: str) -> DiscoveredModel:
    return DiscoveredModel(
        ref=ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id=model_id,
            region="us-east-1",
        ),
        display_name=model_id,
        provider_name="AWS Bedrock",
        source_type="foundation_model",
        capabilities=ModelCapabilities(
            chat=False, seads=False, streaming=True, tool_use=False
        ),
        availability=ModelAvailability.AVAILABLE,
        selectable=False,
        base_selectable=False,
        disabled_reasons=[TOOL_CAPABILITY_UNVERIFIED],
        discovered_at=datetime.now(UTC),
    )


def _unverified_mantle(model_id: str) -> DiscoveredModel:
    """A Mantle model pending a tool-use probe (no surface established yet)."""
    return _mantle_model(model_id).model_copy(
        update={
            "capabilities": ModelCapabilities(
                chat=False, seads=False, streaming=True, tool_use=False
            ),
            "selectable": False,
            "base_selectable": False,
            "disabled_reasons": [TOOL_CAPABILITY_UNVERIFIED],
        }
    )


def test_cache_key_namespaces_by_partition_scope_and_region() -> None:
    service = ModelCatalogService(
        adapters={
            LLMProvider.BEDROCK_RUNTIME: _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
        },
        store=None,
        default_region="us-gov-west-1",
        region_scope="all-regions",
        cache_freshness_seconds=900,
        boto_session=_Session(partition_name="aws-us-gov"),
    )

    assert ":aws-us-gov:all-regions:us-gov-west-1" in service._cache_key


@pytest.mark.asyncio
async def test_cache_only_read_does_not_refresh_when_cache_is_empty() -> None:
    service = _service()
    service.refresh = AsyncMock()

    catalog = await service.get_cached_catalog()

    assert catalog is None
    service.refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_cache_read_failure_is_logged() -> None:
    service = _service(store=_ReadFailureStore())

    with patch("fangorn.entmoot.infrastructure.llm.catalog.logger") as mock_logger:
        catalog = await service.get_cached_catalog()

    assert catalog is None
    mock_logger.warning.assert_called_once()
    assert "read" in mock_logger.warning.call_args.args[0].lower()


@pytest.mark.asyncio
async def test_cache_write_failure_is_logged() -> None:
    service = _service(store=_WriteFailureStore())
    catalog = ModelCatalog(models=[], refreshed_at=datetime.now(UTC))

    with patch("fangorn.entmoot.infrastructure.llm.catalog.logger") as mock_logger:
        assert await service._update_cache(lambda _current: catalog) is None

    mock_logger.warning.assert_called_once()
    assert "write" in mock_logger.warning.call_args.args[0].lower()


@pytest.mark.asyncio
async def test_stale_cache_preserves_last_known_model_selectability() -> None:
    store = _Store()
    store.catalog = ModelCatalog(
        models=[_mantle_model("stale-but-last-known-available")],
        refreshed_at=datetime.now(UTC) - timedelta(hours=1),
    )
    service = _service(store=store)
    service.refresh = AsyncMock()

    catalog = await service.get_catalog(refresh_if_stale=False)

    assert catalog.stale is True
    assert catalog.models[0].stale is True
    assert catalog.models[0].availability == ModelAvailability.AVAILABLE
    assert catalog.models[0].selectable is True
    assert catalog.models[0].disabled_reasons == []
    service.refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_cache_misses_share_one_discovery() -> None:
    runtime = _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
    mantle = _FakeAdapter(LLMProvider.BEDROCK_MANTLE)
    service = _service(
        store=_Store(),
        adapters={
            LLMProvider.BEDROCK_RUNTIME: runtime,
            LLMProvider.BEDROCK_MANTLE: mantle,
        },
    )

    first, second = await asyncio.gather(service.get_catalog(), service.get_catalog())

    assert first == second
    assert runtime.discover_calls == 1
    assert mantle.discover_calls == 1


@pytest.mark.asyncio
async def test_refresh_retains_previous_models_as_stale() -> None:
    runtime = _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
    mantle = _FakeAdapter(
        LLMProvider.BEDROCK_MANTLE,
        discovery=ProviderDiscovery(models=[_mantle_model("openai.gpt-oss-test")]),
    )
    service = _service(
        adapters={
            LLMProvider.BEDROCK_RUNTIME: runtime,
            LLMProvider.BEDROCK_MANTLE: mantle,
        }
    )
    previous = ModelCatalog(
        models=[_mantle_model("openai.gpt-5.previous")],
        refreshed_at=datetime.now(UTC),
    )

    catalog = await service.refresh(previous=previous)
    by_id = {model.ref.model_id: model for model in catalog.models}

    assert by_id["openai.gpt-oss-test"].selectable is True
    retained = by_id["openai.gpt-5.previous"]
    assert retained.availability == ModelAvailability.STALE
    assert retained.selectable is False
    assert retained.stale is True
    assert catalog.errors == {}


@pytest.mark.asyncio
async def test_refresh_merges_partial_adapter_errors() -> None:
    mantle = _FakeAdapter(
        LLMProvider.BEDROCK_MANTLE,
        discovery=ProviderDiscovery(
            errors={"us-east-1": "HTTP 503 from provider catalog"}
        ),
    )
    service = _service(adapters={LLMProvider.BEDROCK_MANTLE: mantle})

    catalog = await service.refresh()

    assert catalog.errors == {
        "bedrock_mantle:us-east-1": "HTTP 503 from provider catalog"
    }


@pytest.mark.asyncio
async def test_refresh_records_whole_adapter_failure() -> None:
    mantle = _FakeAdapter(
        LLMProvider.BEDROCK_MANTLE,
        discover_error=RuntimeError("boom"),
    )
    service = _service(adapters={LLMProvider.BEDROCK_MANTLE: mantle})

    catalog = await service.refresh()

    assert catalog.errors == {"bedrock_mantle": "RuntimeError: boom"}


@pytest.mark.asyncio
async def test_test_model_rejects_an_unregistered_provider() -> None:
    service = _service(
        adapters={
            LLMProvider.BEDROCK_RUNTIME: _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
        }
    )
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE,
        model_id="mantle-model",
        region="us-east-1",
    )

    with pytest.raises(ValueError, match="No adapter registered"):
        await service.test_model(ref)


@pytest.mark.asyncio
async def test_successful_probe_marks_runtime_model_selectable() -> None:
    store = _Store()
    model = _unverified_runtime("anthropic.claude-3-sonnet")
    store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
    service = _service(
        store=store,
        adapters={
            LLMProvider.BEDROCK_RUNTIME: _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
        },
    )

    result = await service.test_model(model.ref)

    assert result.success is True
    verified = store.catalog.models[0]
    assert verified.selectable is True
    assert verified.capabilities.chat is True
    assert verified.capabilities.tool_use is True
    assert verified.metadata["tool_use_verified_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "tool_use_unsupported"),
    [
        (ModelToolProbeError("required tool was not called"), True),
        (TimeoutError("provider timed out"), False),
    ],
)
async def test_failed_probe_distinguishes_unsupported_from_provider_failure(
    error: Exception,
    tool_use_unsupported: bool,
) -> None:
    model = _unverified_runtime("anthropic.claude-3-sonnet")
    adapter = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        probe_error=error,
    )
    service = _service(adapters={LLMProvider.BEDROCK_RUNTIME: adapter})

    result = await service.test_model(model.ref)

    assert result.success is False
    assert result.tool_use_unsupported is tool_use_unsupported
    assert result.error is not None


@pytest.mark.asyncio
async def test_inconclusive_probe_is_not_reported_as_unsupported() -> None:
    # A truncated probe is a non-verdict: success is False but tool_use_unsupported
    # must stay False so the model is not durably marked as not supporting tools.
    model = _unverified_runtime("anthropic.claude-3-sonnet")
    adapter = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        probe_error=ModelProbeInconclusive("probe truncated before a tool call"),
    )
    service = _service(adapters={LLMProvider.BEDROCK_RUNTIME: adapter})

    result = await service.test_model(model.ref)

    assert result.success is False
    assert result.tool_use_unsupported is False
    assert result.error is not None


@pytest.mark.asyncio
async def test_failed_probe_surfaces_the_providers_own_message() -> None:
    # A boto ValidationException's code alone ("ValidationException") is
    # ambiguous across on-demand/inference-profile, temperature, and tool-use
    # rejections. The probe result must carry the AWS Error.Message so an
    # operator can tell them apart — not safe_error's doubled code-only summary.
    from botocore.exceptions import ClientError

    message = "This model doesn't support the temperature field. Remove temperature."
    error = ClientError(
        {"Error": {"Code": "ValidationException", "Message": message}},
        "Converse",
    )
    model = _unverified_runtime("us.openai.gpt-5.6-luna")
    adapter = _FakeAdapter(LLMProvider.BEDROCK_RUNTIME, probe_error=error)
    service = _service(adapters={LLMProvider.BEDROCK_RUNTIME: adapter})

    result = await service.test_model(model.ref)

    assert result.success is False
    assert result.error is not None
    assert message in result.error
    # The old code-only summary is exactly the ambiguity this fixes.
    assert result.error != "ValidationException: ValidationException"


@pytest.mark.asyncio
async def test_refresh_preserves_verified_tool_capability() -> None:
    store = _Store()
    model = _unverified_runtime("anthropic.claude-3-sonnet")
    store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(models=[_unverified_runtime(model.ref.model_id)]),
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_RUNTIME: runtime})
    await service.test_model(model.ref)

    refreshed = await service.refresh()

    verified = refreshed.models[0]
    assert verified.selectable is True
    assert verified.capabilities.chat is True
    assert verified.capabilities.seads is True
    assert verified.capabilities.tool_use is True
    assert verified.metadata["tool_use_verified_at"]


@pytest.mark.asyncio
async def test_successful_probe_records_api_surface() -> None:
    # The surface the probe proved (Mantle Chat Completions vs Responses) is
    # recorded so create_model later builds the matching client.
    store = _Store()
    model = _unverified_mantle("qwen.qwen3-coder")
    store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
    adapter = _FakeAdapter(LLMProvider.BEDROCK_MANTLE, probe_surface="chat_completions")
    service = _service(store=store, adapters={LLMProvider.BEDROCK_MANTLE: adapter})

    result = await service.test_model(model.ref)

    assert result.success is True
    assert store.catalog.models[0].ref.api_surface == "chat_completions"


@pytest.mark.asyncio
async def test_refresh_carries_recorded_api_surface() -> None:
    # A later discovery refresh re-lists the model with no surface metadata
    # (Mantle never reports it); the prior probe's surface must survive.
    store = _Store()
    model = _unverified_mantle("qwen.qwen3-coder")
    store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
    adapter = _FakeAdapter(
        LLMProvider.BEDROCK_MANTLE,
        discovery=ProviderDiscovery(models=[_unverified_mantle(model.ref.model_id)]),
        probe_surface="chat_completions",
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_MANTLE: adapter})
    await service.test_model(model.ref)

    refreshed = await service.refresh()

    assert refreshed.models[0].ref.api_surface == "chat_completions"
    assert refreshed.models[0].selectable is True


def _inconclusive_runtime(model_id: str) -> DiscoveredModel:
    """A discovery result whose availability lookup failed inconclusively."""
    return _mantle_model(model_id).model_copy(
        update={
            "ref": ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id=model_id,
                region="us-east-1",
            ),
            "availability": ModelAvailability.UNAVAILABLE,
            "selectable": False,
            "base_selectable": False,
            "disabled_reasons": ["Model availability could not be verified"],
            "metadata": {AVAILABILITY_UNVERIFIED: True},
        }
    )


def _available_runtime(model_id: str) -> DiscoveredModel:
    return _mantle_model(model_id).model_copy(
        update={
            "ref": ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id=model_id,
                region="us-east-1",
            ),
        }
    )


@pytest.mark.asyncio
async def test_refresh_scope_override_uses_factory_built_adapters() -> None:
    configured = _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
    widened = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(models=[_available_runtime("remote-model")]),
    )
    built_scopes: list[str] = []

    def factory(scope: str) -> dict[LLMProvider, _FakeAdapter]:
        built_scopes.append(scope)
        return {LLMProvider.BEDROCK_RUNTIME: widened}

    service = ModelCatalogService(
        adapters={LLMProvider.BEDROCK_RUNTIME: configured},
        store=_Store(),
        default_region="us-east-1",
        region_scope="single-region",
        cache_freshness_seconds=900,
        boto_session=_Session(),
        adapter_factory=factory,
    )

    refreshed = await service.refresh(region_scope="all-regions")

    assert built_scopes == ["all-regions"]
    assert configured.discover_calls == 0
    assert widened.discover_calls == 1
    assert [m.ref.model_id for m in refreshed.models] == ["remote-model"]

    # The configured scope (explicit or omitted) never touches the factory.
    await service.refresh(region_scope="single-region")
    await service.refresh()
    assert built_scopes == ["all-regions"]
    assert configured.discover_calls == 2


@pytest.mark.asyncio
async def test_refresh_scope_override_without_factory_raises() -> None:
    # _service configures "all-regions", so this override actually differs.
    service = _service(store=_Store())

    with pytest.raises(ValueError, match="adapter_factory"):
        await service.refresh(region_scope="single-region")


@pytest.mark.asyncio
async def test_refresh_retains_prior_verdict_for_inconclusive_availability() -> None:
    # A throttled/timed-out availability lookup degrades freshness, not
    # selectability: the prior conclusive verdict is better evidence.
    store = _Store()
    prior = _available_runtime("anthropic.claude-3-sonnet")
    store.catalog = ModelCatalog(models=[prior], refreshed_at=datetime.now(UTC))
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(models=[_inconclusive_runtime(prior.ref.model_id)]),
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_RUNTIME: runtime})

    refreshed = await service.refresh()

    retained = refreshed.models[0]
    assert retained.availability == ModelAvailability.AVAILABLE
    assert retained.selectable is True
    assert retained.disabled_reasons == []
    # The verdict was carried over, not observed this refresh — the row is
    # marked stale so "could not check" stays distinguishable from "checked".
    assert retained.stale is True


@pytest.mark.asyncio
async def test_refresh_retains_models_when_their_adapter_fails() -> None:
    # An adapter whose discover() raises told us nothing about its models;
    # demoting them would treat an inconclusive result as a verdict.
    store = _Store()
    prior = _available_runtime("anthropic.claude-3-sonnet")
    store.catalog = ModelCatalog(models=[prior], refreshed_at=datetime.now(UTC))
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discover_error=RuntimeError("bedrock unreachable"),
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_RUNTIME: runtime})

    refreshed = await service.refresh()

    retained = refreshed.models[0]
    assert retained.availability == ModelAvailability.AVAILABLE
    assert retained.selectable is True
    assert retained.stale is False
    assert LLMProvider.BEDROCK_RUNTIME.value in refreshed.errors


@pytest.mark.asyncio
async def test_refresh_demotes_models_dropped_by_a_successful_adapter() -> None:
    # A model absent from a *successful* discovery has genuinely gone away and
    # must still be demoted — the failed-adapter guard must not shield it.
    store = _Store()
    kept = _available_runtime("anthropic.claude-3-sonnet")
    dropped = _available_runtime("anthropic.claude-3-haiku")
    store.catalog = ModelCatalog(models=[kept, dropped], refreshed_at=datetime.now(UTC))
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(models=[_available_runtime(kept.ref.model_id)]),
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_RUNTIME: runtime})

    refreshed = await service.refresh()

    by_id = {model.ref.model_id: model for model in refreshed.models}
    assert by_id[kept.ref.model_id].selectable is True
    assert by_id[dropped.ref.model_id].availability == ModelAvailability.STALE
    assert by_id[dropped.ref.model_id].selectable is False
    assert refreshed.errors == {}


@pytest.mark.asyncio
async def test_first_ever_inconclusive_availability_still_fails_closed() -> None:
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(
            models=[_inconclusive_runtime("anthropic.claude-3-sonnet")]
        ),
    )
    service = _service(store=_Store(), adapters={LLMProvider.BEDROCK_RUNTIME: runtime})

    refreshed = await service.refresh()

    model = refreshed.models[0]
    assert model.availability == ModelAvailability.UNAVAILABLE
    assert model.selectable is False


@pytest.mark.asyncio
async def test_inconclusive_availability_carries_prior_capabilities_too() -> None:
    # selectable is a joint function of availability and capabilities. Carrying
    # a prior AVAILABLE/selectable verdict must bring the prior capabilities with
    # it — never leave this refresh's (possibly changed) capabilities beside a
    # prior selectable flag they no longer justify.
    store = _Store()
    prior = _available_runtime("anthropic.claude-3-sonnet")
    store.catalog = ModelCatalog(models=[prior], refreshed_at=datetime.now(UTC))
    current = _inconclusive_runtime(prior.ref.model_id).model_copy(
        update={
            "capabilities": ModelCapabilities(
                chat=False, seads=False, streaming=False, tool_use=False
            )
        }
    )
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(models=[current]),
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_RUNTIME: runtime})

    refreshed = await service.refresh()

    retained = refreshed.models[0]
    assert retained.selectable is True
    # Capabilities came from the same prior row as the verdict, so they agree.
    assert retained.capabilities == prior.capabilities
    assert retained.capabilities.chat is True


@pytest.mark.asyncio
async def test_inconclusive_availability_also_carries_verified_capability() -> None:
    # Restoring the prior AVAILABLE verdict must not drop the prior verified
    # tool capability — one blip would otherwise demote the model twice over.
    store = _Store()
    prior = _available_runtime("anthropic.claude-3-sonnet").model_copy(
        update={"metadata": {"tool_use_verified_at": "2026-01-01T00:00:00+00:00"}}
    )
    store.catalog = ModelCatalog(models=[prior], refreshed_at=datetime.now(UTC))
    runtime = _FakeAdapter(
        LLMProvider.BEDROCK_RUNTIME,
        discovery=ProviderDiscovery(models=[_inconclusive_runtime(prior.ref.model_id)]),
    )
    service = _service(store=store, adapters={LLMProvider.BEDROCK_RUNTIME: runtime})

    refreshed = await service.refresh()

    retained = refreshed.models[0]
    assert retained.availability == ModelAvailability.AVAILABLE
    assert retained.selectable is True
    assert retained.capabilities.tool_use is True
    assert retained.metadata["tool_use_verified_at"]


class _InterleavingStore(_Store):
    """Store whose ``load`` yields, forcing concurrent verifies to interleave.

    Without ``_refresh_lock`` guarding the verify read-modify-write, two
    concurrent ``test_model`` calls each load the same snapshot, apply their own
    single-model update, and the last ``save`` clobbers the other — a persisted
    lost update. The yield makes that interleaving deterministic.
    """

    async def load(self, _key: str) -> ModelCatalog | None:
        # Capture the snapshot, then yield: both concurrent verifies read the
        # same pre-write catalog before either save lands, so the unlocked path
        # would clobber the first writer.
        snapshot = self.catalog
        await asyncio.sleep(0)
        return snapshot


@pytest.mark.asyncio
async def test_concurrent_verifies_do_not_lose_updates() -> None:
    store = _InterleavingStore()
    sonnet = _unverified_runtime("anthropic.claude-3-sonnet")
    haiku = _unverified_runtime("anthropic.claude-3-haiku")
    store.catalog = ModelCatalog(models=[sonnet, haiku], refreshed_at=datetime.now(UTC))
    service = _service(
        store=store,
        adapters={
            LLMProvider.BEDROCK_RUNTIME: _FakeAdapter(LLMProvider.BEDROCK_RUNTIME)
        },
    )

    results = await asyncio.gather(
        service.test_model(sonnet.ref),
        service.test_model(haiku.ref),
    )

    assert all(result.success for result in results)
    # The lock serializes the two whole-catalog writes, so both verifications
    # survive rather than one clobbering the other.
    verified = {model.ref.model_id: model for model in store.catalog.models}
    assert verified[sonnet.ref.model_id].metadata["tool_use_verified_at"]
    assert verified[haiku.ref.model_id].metadata["tool_use_verified_at"]
    assert verified[sonnet.ref.model_id].selectable is True
    assert verified[haiku.ref.model_id].selectable is True


def _route(model_id: str, region: str) -> DiscoveredModel:
    return DiscoveredModel(
        ref=ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id=model_id,
            region=region,
        ),
        display_name="Claude Fable 5",
        provider_name="Anthropic",
        source_type="inference_profile",
        capabilities=ModelCapabilities(
            chat=False, seads=False, streaming=True, tool_use=False
        ),
        availability=ModelAvailability.AVAILABLE,
        selectable=False,
        discovered_at=datetime.now(UTC),
    )


def test_dedupe_routes_collapses_entry_regions() -> None:
    models = [
        _route("anthropic.claude-fable-5", "sa-east-1"),
        _route("anthropic.claude-fable-5", "us-east-1"),
        _route("anthropic.claude-fable-5", "eu-west-1"),
        _route("global.anthropic.claude-fable-5", "ap-northeast-1"),
        _route("global.anthropic.claude-fable-5", "ap-south-1"),
        _route("global.anthropic.claude-fable-5", "us-east-1"),
        _route("eu.anthropic.claude-fable-5", "eu-west-1"),
        _route("eu.anthropic.claude-fable-5", "eu-central-1"),
    ]

    result = ModelCatalogService._dedupe_routes(models, "us-east-1")

    kept = sorted((m.ref.model_id, m.ref.region) for m in result)
    assert kept == [
        ("anthropic.claude-fable-5", "us-east-1"),
        ("eu.anthropic.claude-fable-5", "eu-central-1"),
        ("global.anthropic.claude-fable-5", "us-east-1"),
    ]


def test_dedupe_routes_keeps_context_window_skus_distinct() -> None:
    models = [
        _route("anthropic.claude-3-haiku-v1:0", "us-east-1"),
        _route("anthropic.claude-3-haiku-v1:0", "eu-west-1"),
        _route("anthropic.claude-3-haiku-v1:0:200k", "us-east-1"),
        _route("anthropic.claude-3-haiku-v1:0:48k", "us-west-2"),
    ]

    result = ModelCatalogService._dedupe_routes(models, "us-east-1")

    assert sorted(m.ref.model_id for m in result) == [
        "anthropic.claude-3-haiku-v1:0",
        "anthropic.claude-3-haiku-v1:0:200k",
        "anthropic.claude-3-haiku-v1:0:48k",
    ]


def test_dedupe_routes_prefers_selectable_over_default_region() -> None:
    # A selectable route in a remote region must win over a non-selectable
    # route reachable from the platform's own region: dedup must never drop a
    # runnable route for an unusable same-id sibling just because the latter is
    # local.
    local_unselectable = _route("global.anthropic.claude-fable-5", "us-east-1")
    remote_selectable = _route(
        "global.anthropic.claude-fable-5", "eu-west-1"
    ).model_copy(update={"selectable": True})

    result = ModelCatalogService._dedupe_routes(
        [local_unselectable, remote_selectable], "us-east-1"
    )

    assert len(result) == 1
    assert result[0].ref.region == "eu-west-1"
    assert result[0].selectable is True


def test_dedupe_routes_prefers_available_over_stale() -> None:
    stale = _route("global.anthropic.claude-fable-5", "us-east-1").model_copy(
        update={"availability": ModelAvailability.STALE, "stale": True}
    )
    available = _route("global.anthropic.claude-fable-5", "eu-west-1")

    result = ModelCatalogService._dedupe_routes([stale, available], "us-east-1")

    assert len(result) == 1
    assert result[0].ref.region == "eu-west-1"


class _BlockingDiscoveryAdapter(_FakeAdapter):
    """Adapter whose ``discover`` parks until released, holding refresh's lock.

    ``refresh()`` holds ``_refresh_lock`` across the whole discovery fan-out, so
    a discovery that has not returned stands in for a slow multi-region refresh
    that is still in flight.
    """

    def __init__(self, provider: LLMProvider, *, discovery: ProviderDiscovery):
        super().__init__(provider, discovery=discovery)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def discover(self) -> ProviderDiscovery:
        self.started.set()
        await self.release.wait()
        return await super().discover()


class TestVerifyDuringRefresh:
    @pytest.mark.asyncio
    async def test_probe_returns_within_bound_while_refresh_in_flight(
        self,
    ) -> None:
        # A probe whose verdict is already in hand must not hold the admin's
        # request open for a whole discovery fan-out just to persist the mark.
        store = _Store()
        model = _unverified_runtime("anthropic.claude-3-sonnet")
        store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
        adapter = _BlockingDiscoveryAdapter(
            LLMProvider.BEDROCK_RUNTIME,
            discovery=ProviderDiscovery(models=[model]),
        )
        service = ModelCatalogService(
            adapters={LLMProvider.BEDROCK_RUNTIME: adapter},
            store=store,
            default_region="us-east-1",
            region_scope="all-regions",
            cache_freshness_seconds=900,
            boto_session=_Session(),
            verify_lock_timeout_seconds=0.05,
        )
        refresh = asyncio.create_task(service.refresh())
        await adapter.started.wait()
        try:
            result = await asyncio.wait_for(service.test_model(model.ref), 1.0)

            assert result.success is True
            assert result.verification_persisted is False
            # The mark was deferred, not written: the snapshot is untouched
            # and the verdict is re-derived on the next probe.
            assert "tool_use_verified_at" not in store.catalog.models[0].metadata
        finally:
            adapter.release.set()
            await refresh

    @pytest.mark.asyncio
    async def test_probe_persists_mark_with_no_refresh_in_flight(self) -> None:
        store = _Store()
        model = _unverified_runtime("anthropic.claude-3-sonnet")
        store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
        service = _service(store=store)

        result = await service.test_model(model.ref)

        assert result.success is True
        assert result.verification_persisted is True
        assert store.catalog.models[0].metadata["tool_use_verified_at"]


class TestCrossReplicaVerifyDuringRefresh:
    """A refresh on one replica must not clobber a mark saved by another.

    ``_refresh_lock`` is per-process, so two replicas sharing one snapshot row
    are serialized only by the store. Replica B loads the snapshot, then parks
    in discovery; replica A probes the model and saves the verified mark; B's
    refresh then saves a catalog derived from its pre-mark copy. A blind save
    there is a last-write-wins lost update: the model reverts to unselectable.
    """

    @pytest.mark.asyncio
    async def test_refresh_keeps_mark_saved_by_another_replica(self) -> None:
        store = _Store()
        model = _unverified_runtime("anthropic.claude-3-sonnet")
        store.catalog = ModelCatalog(models=[model], refreshed_at=datetime.now(UTC))
        blocking = _BlockingDiscoveryAdapter(
            LLMProvider.BEDROCK_RUNTIME,
            discovery=ProviderDiscovery(models=[model]),
        )
        replica_b = _service(
            store=store, adapters={LLMProvider.BEDROCK_RUNTIME: blocking}
        )
        replica_a = _service(store=store)

        refresh = asyncio.create_task(replica_b.refresh())
        await blocking.started.wait()
        try:
            result = await replica_a.test_model(model.ref)
            assert result.success is True
            assert result.verification_persisted is True
        finally:
            blocking.release.set()
        catalog = await refresh

        saved = store.catalog.models[0]
        assert saved.metadata["tool_use_verified_at"]
        assert saved.selectable is True
        assert saved.capabilities.tool_use is True
        # The refresh's own return value reflects the merged row, too.
        assert catalog.models[0].selectable is True

    @pytest.mark.asyncio
    async def test_refresh_keeps_newer_mark_over_its_loaded_one(self) -> None:
        # B loaded an older verification; A re-verifies on a new surface while
        # B is in flight. The merge must keep A's newer mark and surface.
        store = _Store()
        base_model = _unverified_mantle("openai.gpt-oss-120b")
        old = ModelCatalogService._apply_verified_tool_capability(
            base_model, "2026-01-01T00:00:00+00:00", "chat_completions"
        )
        store.catalog = ModelCatalog(models=[old], refreshed_at=datetime.now(UTC))
        blocking = _BlockingDiscoveryAdapter(
            LLMProvider.BEDROCK_MANTLE,
            discovery=ProviderDiscovery(models=[base_model]),
        )
        replica_b = _service(
            store=store, adapters={LLMProvider.BEDROCK_MANTLE: blocking}
        )
        replica_a = _service(
            store=store,
            adapters={
                LLMProvider.BEDROCK_MANTLE: _FakeAdapter(
                    LLMProvider.BEDROCK_MANTLE, probe_surface="responses"
                )
            },
        )

        refresh = asyncio.create_task(replica_b.refresh())
        await blocking.started.wait()
        try:
            assert (await replica_a.test_model(old.ref)).verification_persisted
        finally:
            blocking.release.set()
        await refresh

        saved = store.catalog.models[0]
        assert saved.metadata["tool_use_verified_at"] > "2026-01-01T00:00:00+00:00"
        assert saved.ref.api_surface == "responses"
        assert saved.selectable is True

    @pytest.mark.asyncio
    async def test_concurrent_verify_of_lower_ranked_route_survives_dedupe(
        self,
    ) -> None:
        # Two routes share a model id. The snapshot holds only the remote one
        # (B, us-west-2); this refresh newly observes the home-region route (A,
        # us-east-1). Unverified, A outranks B, so dedupe keeps A — unless B's
        # verification is applied first, which makes B selectable and the
        # winner. A verify of B landing mid-refresh must reach the same saved
        # catalog as verify-then-refresh: the merge has to run before dedupe.
        model_id = "anthropic.claude-3-sonnet"
        home = _unverified_runtime(model_id)
        remote = home.model_copy(
            update={"ref": home.ref.model_copy(update={"region": "us-west-2"})}
        )

        def seeded_store() -> _Store:
            store = _Store()
            store.catalog = ModelCatalog(
                models=[remote], refreshed_at=datetime.now(UTC)
            )
            return store

        def adapter() -> _BlockingDiscoveryAdapter:
            return _BlockingDiscoveryAdapter(
                LLMProvider.BEDROCK_RUNTIME,
                discovery=ProviderDiscovery(models=[home, remote]),
            )

        # Sequential: verify B, then refresh.
        sequential_store = seeded_store()
        sequential_adapter = adapter()
        sequential_adapter.release.set()
        sequential = _service(
            store=sequential_store,
            adapters={LLMProvider.BEDROCK_RUNTIME: sequential_adapter},
        )
        assert (await sequential.test_model(remote.ref)).verification_persisted
        await sequential.refresh()

        # Concurrent: replica A verifies B while replica B's refresh is parked.
        concurrent_store = seeded_store()
        blocking = adapter()
        replica_b = _service(
            store=concurrent_store, adapters={LLMProvider.BEDROCK_RUNTIME: blocking}
        )
        replica_a = _service(store=concurrent_store)
        refresh = asyncio.create_task(replica_b.refresh())
        await blocking.started.wait()
        try:
            assert (await replica_a.test_model(remote.ref)).verification_persisted
        finally:
            blocking.release.set()
        returned = await refresh

        def outcome(catalog: ModelCatalog) -> list[tuple]:
            return [
                (
                    model.ref.key,
                    model.selectable,
                    model.capabilities.tool_use,
                    bool(model.metadata.get("tool_use_verified_at")),
                )
                for model in catalog.models
            ]

        expected = [(remote.ref.key, True, True, True)]
        assert outcome(sequential_store.catalog) == expected
        assert outcome(concurrent_store.catalog) == expected
        assert outcome(returned) == expected

    @staticmethod
    def _rows(catalog: ModelCatalog) -> list[tuple]:
        return [
            (
                model.ref.key,
                model.availability,
                model.selectable,
                model.capabilities.tool_use,
                bool(model.metadata.get("tool_use_verified_at")),
            )
            for model in catalog.models
        ]

    @pytest.mark.asyncio
    async def test_concurrent_verify_of_unobserved_route_matches_sequential(
        self,
    ) -> None:
        # The refresh does not observe the verified route (a narrower or partial
        # discovery), so it is demoted to stale. Sequentially the demotion copies
        # the verified row, mark and all, and the next refresh that sees the
        # route again carries the mark back. Concurrently the demoted candidate
        # is a copy of the pre-verify row; the save must still keep the mark.
        verified = _unverified_runtime("anthropic.claude-3-sonnet")
        other = _unverified_runtime("anthropic.claude-3-haiku")

        def seeded_store() -> _Store:
            store = _Store()
            store.catalog = ModelCatalog(
                models=[verified, other], refreshed_at=datetime.now(UTC)
            )
            return store

        def partial() -> _BlockingDiscoveryAdapter:
            return _BlockingDiscoveryAdapter(
                LLMProvider.BEDROCK_RUNTIME,
                discovery=ProviderDiscovery(models=[other]),
            )

        def full() -> _FakeAdapter:
            return _FakeAdapter(
                LLMProvider.BEDROCK_RUNTIME,
                discovery=ProviderDiscovery(models=[verified, other]),
            )

        # Sequential: verify, then the partial refresh.
        sequential_store = seeded_store()
        sequential_adapter = partial()
        sequential_adapter.release.set()
        sequential = _service(
            store=sequential_store,
            adapters={LLMProvider.BEDROCK_RUNTIME: sequential_adapter},
        )
        assert (await sequential.test_model(verified.ref)).verification_persisted
        await sequential.refresh()

        # Concurrent: replica A verifies while replica B's partial refresh parks.
        concurrent_store = seeded_store()
        blocking = partial()
        replica_b = _service(
            store=concurrent_store, adapters={LLMProvider.BEDROCK_RUNTIME: blocking}
        )
        replica_a = _service(store=concurrent_store)
        refresh = asyncio.create_task(replica_b.refresh())
        await blocking.started.wait()
        try:
            assert (await replica_a.test_model(verified.ref)).verification_persisted
        finally:
            blocking.release.set()
        returned = await refresh

        assert self._rows(concurrent_store.catalog) == self._rows(
            sequential_store.catalog
        )
        assert self._rows(returned) == self._rows(sequential_store.catalog)
        stale = next(
            m for m in concurrent_store.catalog.models if m.ref.key == verified.ref.key
        )
        assert stale.availability == ModelAvailability.STALE
        assert stale.selectable is False
        assert stale.metadata["tool_use_verified_at"]

        # The next refresh that observes the route again makes it selectable
        # from the carried mark, without a re-probe — in both histories.
        for store in (sequential_store, concurrent_store):
            await _service(
                store=store, adapters={LLMProvider.BEDROCK_RUNTIME: full()}
            ).refresh()
        assert self._rows(concurrent_store.catalog) == self._rows(
            sequential_store.catalog
        )
        back = next(
            m for m in concurrent_store.catalog.models if m.ref.key == verified.ref.key
        )
        assert back.selectable is True

    @pytest.mark.asyncio
    async def test_route_added_and_verified_mid_refresh_is_retained(self) -> None:
        # While B's refresh is in flight, replica A refreshes (observing a new
        # route x), then verifies x. B's discovery never saw x. Sequentially B
        # would have loaded A's row and demoted x to stale with its mark; the
        # concurrent save must not drop x from the snapshot.
        x = _unverified_runtime("anthropic.claude-3-sonnet")
        y = _unverified_runtime("anthropic.claude-3-haiku")

        def seeded_store() -> _Store:
            store = _Store()
            store.catalog = ModelCatalog(models=[y], refreshed_at=datetime.now(UTC))
            return store

        def b_adapter() -> _BlockingDiscoveryAdapter:
            return _BlockingDiscoveryAdapter(
                LLMProvider.BEDROCK_RUNTIME, discovery=ProviderDiscovery(models=[y])
            )

        def a_service(store: _Store) -> ModelCatalogService:
            return _service(
                store=store,
                adapters={
                    LLMProvider.BEDROCK_RUNTIME: _FakeAdapter(
                        LLMProvider.BEDROCK_RUNTIME,
                        discovery=ProviderDiscovery(models=[x, y]),
                    )
                },
            )

        # Sequential: A refreshes and verifies x, then B refreshes.
        sequential_store = seeded_store()
        replica_a = a_service(sequential_store)
        await replica_a.refresh()
        assert (await replica_a.test_model(x.ref)).verification_persisted
        sequential_adapter = b_adapter()
        sequential_adapter.release.set()
        await _service(
            store=sequential_store,
            adapters={LLMProvider.BEDROCK_RUNTIME: sequential_adapter},
        ).refresh()

        # Concurrent: B parks after its load; A refreshes and verifies x.
        concurrent_store = seeded_store()
        blocking = b_adapter()
        replica_b = _service(
            store=concurrent_store, adapters={LLMProvider.BEDROCK_RUNTIME: blocking}
        )
        refresh = asyncio.create_task(replica_b.refresh())
        await blocking.started.wait()
        try:
            replica_a = a_service(concurrent_store)
            await replica_a.refresh()
            assert (await replica_a.test_model(x.ref)).verification_persisted
        finally:
            blocking.release.set()
        returned = await refresh

        assert self._rows(concurrent_store.catalog) == self._rows(
            sequential_store.catalog
        )
        assert self._rows(returned) == self._rows(sequential_store.catalog)
        retained = next(
            m for m in concurrent_store.catalog.models if m.ref.key == x.ref.key
        )
        assert retained.availability == ModelAvailability.STALE
        assert retained.metadata["tool_use_verified_at"]

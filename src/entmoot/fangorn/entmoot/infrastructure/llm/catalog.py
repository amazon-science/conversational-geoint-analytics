"""Provider-neutral model catalog: discovery orchestration, cache, verification.

Everything that varies per provider lives behind ``LLMProviderAdapter``. This
service fans out ``discover()`` across the registered adapters, merges their
results, retains a durable snapshot, carries verified tool-use capability across
refreshes, and serves the ``IModelCatalogService`` port. It holds no region,
concurrency, or provider SDK concept — only the deployment identity used for the
cache scope key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fangorn.entmoot.domain.interfaces.model_catalog import IModelCatalogStore
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCatalog,
    ModelRef,
    ModelTestResult,
)
from fangorn.entmoot.infrastructure.llm import base
from fangorn.entmoot.infrastructure.llm.aws import BotoSession
from fangorn.entmoot.infrastructure.llm.base import LLMProviderAdapter
from fangorn.heartwood.aws import get_aws_session
from fangorn.heartwood.logging import logger

_CACHE_SCHEMA_VERSION = 3
_CACHE_KEY = f"llm:model-catalog:v{_CACHE_SCHEMA_VERSION}"
_DEFAULT_VERIFY_LOCK_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, order=True, slots=True)
class _RouteRank:
    """Preference ordering among duplicate routes to the same model id.

    ``order=True`` compares fields top-to-bottom like a tuple, so field order
    *is* the preference order — the smallest ``_RouteRank`` wins. Each boolean
    is negated so the desirable state is ``False`` and sorts first (``False <
    True``), mirroring ``ModelCatalog.find``'s ``(not model.selectable, ...)``
    key. Preference, in order:

    1. selectable routes (a route the platform can actually run) over
       non-selectable ones — so dedup never drops a runnable route for an
       unusable same-id sibling;
    2. available routes over degraded (stale/unavailable) ones;
    3. routes reachable from the platform's own region over remote ones;
    4. region name, as a deterministic final tiebreak.
    """

    not_selectable: bool
    not_available: bool
    not_default_region: bool
    region: str

    @classmethod
    def of(cls, model: DiscoveredModel, default_region: str) -> "_RouteRank":
        return cls(
            not_selectable=not model.selectable,
            not_available=model.availability != ModelAvailability.AVAILABLE,
            not_default_region=model.ref.region != default_region,
            region=model.ref.region,
        )


class ModelCatalogService:
    """Discovers and caches every model visible to the platform role."""

    def __init__(
        self,
        *,
        adapters: Mapping[LLMProvider, LLMProviderAdapter],
        store: IModelCatalogStore | None,
        default_region: str,
        region_scope: str,
        cache_freshness_seconds: int,
        boto_session: BotoSession | None = None,
        adapter_factory: Callable[[str], Mapping[LLMProvider, LLMProviderAdapter]]
        | None = None,
        verify_lock_timeout_seconds: float = _DEFAULT_VERIFY_LOCK_TIMEOUT_SECONDS,
    ) -> None:
        self._adapters = dict(adapters)
        self._adapter_factory = adapter_factory
        self._region_scope = region_scope
        self._store = store
        self._default_region = default_region
        self._freshness = timedelta(seconds=cache_freshness_seconds)
        session = boto_session or get_aws_session()
        partition = session.get_partition_for_region(default_region)
        # The scope key encodes the deployment's discovery posture (partition,
        # region scope, home region) so one deployment can retain distinct
        # catalogs for distinct IAM postures.
        self._cache_key = f"{_CACHE_KEY}:{partition}:{region_scope}:{default_region}"
        self._refresh_lock = asyncio.Lock()
        # Bound on how long a probe waits to persist its verified mark. refresh()
        # holds the lock across its whole discovery fan-out, so an unbounded
        # wait would hold the probe's request open for the entire refresh.
        self._verify_lock_timeout = verify_lock_timeout_seconds

    def _scoped_adapters(
        self, region_scope: str | None
    ) -> Mapping[LLMProvider, LLMProviderAdapter]:
        """Adapters for one refresh: configured by default, rebuilt on override."""
        if region_scope is None or region_scope == self._region_scope:
            return self._adapters
        if self._adapter_factory is None:
            raise ValueError(
                "A region_scope override requires an adapter_factory; "
                "this service was constructed without one"
            )
        return self._adapter_factory(region_scope)

    async def get_catalog(self, *, refresh_if_stale: bool = True) -> ModelCatalog:
        """Return the cache, refreshing when absent or older than freshness."""
        cached = await self._load_cache()
        if cached is not None and not self._is_stale(cached):
            return cached
        if not refresh_if_stale and cached is not None:
            return self._mark_catalog_stale(cached)
        return await self.refresh(previous=cached, force=False)

    async def get_cached_catalog(self) -> ModelCatalog | None:
        """Return cached discovery data without making provider calls."""
        cached = await self._load_cache()
        if cached is None:
            return None
        if self._is_stale(cached):
            return self._mark_catalog_stale(cached)
        return cached

    async def refresh(
        self,
        *,
        previous: ModelCatalog | None = None,
        force: bool = True,
        region_scope: str | None = None,
    ) -> ModelCatalog:
        """Fan out discovery across adapters and retain missing cached rows.

        ``region_scope`` widens (or narrows) this one refresh without changing
        the deployment's configured scope: override adapters are built by the
        injected factory, and the result merges into the deployment's own
        snapshot — models a later narrower refresh does not re-observe are
        retained as stale rather than dropped.
        """
        async with self._refresh_lock:
            current = await self._load_cache()
            if not force and current is not None and not self._is_stale(current):
                return current
            if current is not None:
                previous = current

            adapters = list(self._scoped_adapters(region_scope).values())
            results = await asyncio.gather(
                *(adapter.discover() for adapter in adapters),
                return_exceptions=True,
            )

            discovered: dict[str, DiscoveredModel] = {}
            errors: dict[str, str] = {}
            for adapter, result in zip(adapters, results, strict=True):
                provider = adapter.provider.value
                if isinstance(result, BaseException):
                    if not isinstance(result, Exception):
                        raise result
                    errors[provider] = base.safe_error(result)
                    continue
                for model in result.models:
                    discovered[model.ref.key] = model
                for key, message in result.errors.items():
                    errors[f"{provider}:{key}"] = message

            refreshed_at = datetime.now(UTC)

            def build(latest: ModelCatalog | None) -> ModelCatalog:
                # The merge with the prior snapshot runs here, against the row
                # as it is at save time, so a concurrent refresh-then-save
                # derives exactly what a sequential one would: verified marks,
                # newly added rows and their demotions all come from ``latest``.
                # It runs before dedupe, which ranks selectable routes first: a
                # route verified concurrently must carry its mark when ranked,
                # or a same-id sibling outranks it and the mark is lost with it.
                prior_catalog = latest if latest is not None else previous
                deduped = self._dedupe_routes(
                    self._merge_prior(discovered, prior_catalog, errors),
                    self._default_region,
                )
                return ModelCatalog(
                    models=sorted(
                        deduped,
                        key=lambda item: (
                            item.provider_name.lower(),
                            item.display_name.lower(),
                            item.ref.region,
                            item.ref.model_id,
                        ),
                    ),
                    refreshed_at=refreshed_at,
                    stale=False,
                    errors=errors,
                )

            # The fan-out above ran after the snapshot was loaded, and another
            # replica may have saved a verified mark (or a whole refresh) since.
            # Build the catalog from the row as it is *now*, under the store's
            # row lock, so this save cannot clobber that write (the per-process
            # lock does not span replicas). The row lock is held only for this
            # brief write.
            saved = await self._update_cache(build)
            return saved or build(None)

    @staticmethod
    def _dedupe_routes(
        models: list[DiscoveredModel],
        default_region: str,
    ) -> list[DiscoveredModel]:
        """Collapse a model id seen across many entry regions to one route.

        The same model id is listed by every region it can be invoked from — a
        regional foundation model appears in each region it is offered, and a
        cross-region inference profile appears in every region of its
        geography. The model id (which already encodes provider surface,
        geography, and context-window SKU) is the identity; the entry region is
        not a governance dimension. Keep one representative per
        (provider, model_id), preferring an available route reachable from the
        platform's own region. Application-inference profiles embed the region
        in their ARN, so they remain naturally distinct.
        """

        best: dict[tuple[LLMProvider, str], DiscoveredModel] = {}
        best_rank: dict[tuple[LLMProvider, str], _RouteRank] = {}
        for model in models:
            key = (model.ref.provider, model.ref.model_id)
            rank = _RouteRank.of(model, default_region)
            if key not in best or rank < best_rank[key]:
                best[key] = model
                best_rank[key] = rank
        return list(best.values())

    async def test_model(self, ref: ModelRef) -> ModelTestResult:
        """Verify minimal inference and the tool-use contract Entmoot requires."""
        started = datetime.now(UTC)
        adapter = self._adapters.get(ref.provider)
        if adapter is None:
            raise ValueError(
                f"No adapter registered for provider {ref.provider.value!r}"
            )
        try:
            api_surface = await adapter.probe_model(ref)
        except base.ModelProbeInconclusive as error:
            # Not a refusal — the turn was truncated before a tool call. Report
            # it as a non-verdict (tool_use_unsupported stays False) so the model
            # is not durably marked unsupported.
            error_message = base.probe_error(error)
            logger.warning(
                "LLM model probe inconclusive",
                provider=ref.provider.value,
                model_id=ref.model_id,
                region=ref.region,
                error=error_message,
            )
            return ModelTestResult(
                ref=ref,
                success=False,
                latency_ms=self._elapsed_ms(started),
                error=error_message,
            )
        except base.ModelToolProbeError as error:
            error_message = base.probe_error(error)
            logger.warning(
                "LLM model probe rejected required tool use",
                provider=ref.provider.value,
                model_id=ref.model_id,
                region=ref.region,
                error=error_message,
            )
            return ModelTestResult(
                ref=ref,
                success=False,
                latency_ms=self._elapsed_ms(started),
                error=error_message,
                tool_use_unsupported=True,
            )
        except Exception as error:
            error_message = base.probe_error(error)
            logger.warning(
                "LLM model probe failed",
                provider=ref.provider.value,
                model_id=ref.model_id,
                region=ref.region,
                error=error_message,
            )
            return ModelTestResult(
                ref=ref,
                success=False,
                latency_ms=self._elapsed_ms(started),
                error=error_message,
            )
        is_persisted = await self._mark_tool_capability_verified(
            ref, api_surface=api_surface
        )
        return ModelTestResult(
            ref=ref,
            success=True,
            latency_ms=self._elapsed_ms(started),
            verification_persisted=is_persisted,
        )

    @staticmethod
    def _elapsed_ms(started: datetime) -> int:
        return int((datetime.now(UTC) - started).total_seconds() * 1000)

    async def _load_cache(self) -> ModelCatalog | None:
        if self._store is None:
            return None
        try:
            return await self._store.load(self._cache_key)
        except Exception as error:
            logger.warning(
                "Failed to read model catalog snapshot",
                cache_key=self._cache_key,
                error=base.safe_error(error),
            )
            return None

    async def _update_cache(
        self, fn: Callable[[ModelCatalog | None], ModelCatalog | None]
    ) -> ModelCatalog | None:
        """Atomically read-modify-write the snapshot through the store.

        Returns:
            The persisted catalog, or ``None`` when there is no store, ``fn``
            declined to write, or the write failed.
        """
        if self._store is None:
            return None
        try:
            return await self._store.update(self._cache_key, fn)
        except Exception as error:
            logger.warning(
                "Failed to write model catalog snapshot",
                cache_key=self._cache_key,
                error=base.safe_error(error),
            )
            return None

    async def _mark_tool_capability_verified(
        self, ref: ModelRef, *, api_surface: str | None = None
    ) -> bool:
        """Persist a successful probe's verified tool-use mark on the snapshot.

        Returns:
            Whether the mark was written to the durable snapshot. ``False`` when
            there is no snapshot or row to mark, when the write fails, or when a
            refresh held the lock past the bound — the probe verdict still
            stands, and the mark is re-derived on the next probe.
        """
        # Correctness across replicas comes from the store: the mark is applied
        # to the row as it is at write time, under its row lock, and refresh()
        # merges marks from the current row when it saves. The per-process
        # lock only keeps this process's verify from interleaving with its own
        # refresh; its acquisition is bounded because the verdict is already in
        # hand, so the caller must not block on a whole discovery fan-out.
        try:
            await asyncio.wait_for(
                self._refresh_lock.acquire(), timeout=self._verify_lock_timeout
            )
        except TimeoutError:
            logger.warning(
                "Model catalog refresh in flight; verified mark deferred, "
                "re-derived on next probe",
                provider=ref.provider.value,
                model_id=ref.model_id,
                region=ref.region,
                timeout_seconds=self._verify_lock_timeout,
            )
            return False
        verified_at = datetime.now(UTC).isoformat()

        def mark(catalog: ModelCatalog | None) -> ModelCatalog | None:
            if catalog is None:
                return None
            updated = False
            models: list[DiscoveredModel] = []
            for model in catalog.models:
                if model.ref.key != ref.key:
                    models.append(model)
                    continue
                models.append(
                    self._apply_verified_tool_capability(
                        model, verified_at, api_surface
                    )
                )
                updated = True
            if not updated:
                return None
            return catalog.model_copy(update={"models": models})

        try:
            return await self._update_cache(mark) is not None
        finally:
            self._refresh_lock.release()

    @classmethod
    def _carry_verified_tool_capability(
        cls, model: DiscoveredModel, prior: DiscoveredModel
    ) -> DiscoveredModel:
        """Re-apply ``prior``'s verified tool-use mark to a fresh ``model`` row.

        A verification only carries onto an available model; the prior row's
        ``api_surface`` (the surface the probe proved) is carried with it.
        """
        verified_at = prior.metadata.get(base.TOOL_CAPABILITY_VERIFIED_AT)
        if not verified_at or model.availability != ModelAvailability.AVAILABLE:
            return model
        return cls._apply_verified_tool_capability(
            model, verified_at, prior.ref.api_surface
        )

    @classmethod
    def _merge_prior(
        cls,
        discovered: dict[str, DiscoveredModel],
        prior_catalog: ModelCatalog | None,
        errors: dict[str, str],
    ) -> list[DiscoveredModel]:
        """Merge a refresh's discovered routes with the prior snapshot's rows.

        A discovered route inherits the prior row's conclusive availability
        verdict (when this lookup was inconclusive) and its verified tool-use
        mark. A prior row this refresh did not observe is carried unchanged when
        discovery for its provider or region failed, and is otherwise demoted to
        stale — a copy of the prior row, so it keeps its verified mark for the
        next refresh that observes it again.

        Returns:
            The pre-dedupe candidate routes.
        """
        discovered = dict(discovered)
        if prior_catalog is None:
            return list(discovered.values())
        prior_by_key = {model.ref.key: model for model in prior_catalog.models}
        for key, model in list(discovered.items()):
            prior = prior_by_key.get(key)
            if prior is None:
                continue
            if model.metadata.get(base.AVAILABILITY_UNVERIFIED):
                # The availability lookup failed inconclusively; a prior
                # conclusive verdict is better evidence than "could not be
                # verified", so a throttle or timeout degrades freshness, not
                # selectability. A first-ever discovery (no prior) still fails
                # closed.
                #
                # selectability is a joint function of availability and
                # capabilities, so the whole selectability sub-state
                # (availability, capabilities, both selectable flags, and the
                # reasons) is carried from the same prior row — never a prior
                # verdict spliced onto this refresh's capabilities, which would
                # let selectable and capabilities disagree.
                model = model.model_copy(
                    update={
                        "availability": prior.availability,
                        "capabilities": prior.capabilities,
                        "selectable": prior.selectable,
                        "base_selectable": prior.base_selectable,
                        "disabled_reasons": prior.disabled_reasons,
                        # The verdict is carried over, not observed: flag the
                        # row stale so "we could not check" stays
                        # distinguishable from "we checked".
                        "stale": True,
                    }
                )
            discovered[key] = cls._carry_verified_tool_capability(model, prior)
        for model in prior_catalog.models:
            if model.ref.key in discovered:
                continue
            provider = model.ref.provider.value
            if provider in errors or f"{provider}:{model.ref.region}" in errors:
                # Discovery failed for this model's provider (or its region),
                # so its absence is not evidence it is gone — demoting it would
                # treat an inconclusive result as a verdict. Carry the prior
                # row forward unchanged; a model dropped by a *successful*
                # discovery still demotes below.
                discovered[model.ref.key] = model
                continue
            reasons = list(model.disabled_reasons)
            if "Not observed during the latest refresh" not in reasons:
                reasons.append("Not observed during the latest refresh")
            discovered[model.ref.key] = model.model_copy(
                update={
                    "availability": ModelAvailability.STALE,
                    "selectable": False,
                    "base_selectable": False,
                    "disabled_reasons": reasons,
                    "stale": True,
                }
            )
        return list(discovered.values())

    @staticmethod
    def _apply_verified_tool_capability(
        model: DiscoveredModel,
        verified_at: str,
        api_surface: str | None = None,
    ) -> DiscoveredModel:
        """Promote a model to verified tool-use and stamp the verification time.

        The single transform shared by the two verified-capability paths: the
        live probe result (``test_model``) and carrying a prior verification
        across a refresh. Both upgrade ``chat``/``seads`` to the model's
        streaming support, set ``tool_use``, drop the tool-capability caveats,
        and re-derive selectability from availability.

        ``api_surface`` (the invocation surface the probe proved, or the prior
        row's when carrying across a refresh) is stamped onto ``ref.api_surface``
        so ``create_model`` builds the matching client. A ``None`` leaves the
        ref's surface untouched — a fresh discovery row carrying a prior
        verification keeps the prior surface.
        """
        capabilities = model.capabilities.model_copy(
            update={
                "chat": model.capabilities.streaming,
                "seads": model.capabilities.streaming,
                "tool_use": True,
            }
        )
        reasons = [
            reason
            for reason in model.disabled_reasons
            if reason
            not in {
                base.TOOL_CAPABILITY_UNVERIFIED,
                base.TOOL_CAPABILITY_UNSUPPORTED,
            }
        ]
        selectable = (
            model.availability == ModelAvailability.AVAILABLE and capabilities.chat
        )
        update: dict = {
            "capabilities": capabilities,
            "selectable": selectable,
            "base_selectable": selectable,
            "disabled_reasons": reasons,
            "metadata": {
                **model.metadata,
                base.TOOL_CAPABILITY_VERIFIED_AT: verified_at,
            },
        }
        if api_surface is not None:
            update["ref"] = model.ref.model_copy(update={"api_surface": api_surface})
        return model.model_copy(update=update)

    def _is_stale(self, catalog: ModelCatalog) -> bool:
        return datetime.now(UTC) - catalog.refreshed_at > self._freshness

    @staticmethod
    def _mark_catalog_stale(catalog: ModelCatalog) -> ModelCatalog:
        return catalog.model_copy(
            update={
                "stale": True,
                "models": [
                    model.model_copy(update={"stale": True}) for model in catalog.models
                ],
            }
        )


__all__ = ["ModelCatalogService"]

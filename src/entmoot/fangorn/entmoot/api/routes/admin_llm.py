"""Platform LLM administration endpoints — routing policy + model discovery.

The platform runs a single, revisioned LLM routing policy (a primary model plus
an ordered fallback chain and a model-id governance policy). These endpoints let
a platform administrator read and replace that policy under optimistic
concurrency, audit its change history, and browse the models discovery has
observed.

The whole surface is platform-scoped, not workspace-scoped: one policy governs
every tenant, so the router gates on ``require_platform_admin`` rather than a
workspace grant. Delegated executions never carry platform admin, so a scheduled
script cannot reach these routes even when its grantor is an admin.
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from fangorn.entmoot.api.admin_errors import revision_conflict
from fangorn.entmoot.api.dependencies import (
    LLMSettingsServiceDep,
    ModelCatalogServiceDep,
    RequestContextDep,
)
from fangorn.entmoot.domain.interfaces.model_catalog import IModelCatalogService
from fangorn.entmoot.domain.model_governance import ModelChainDeniedError
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelDiscoveryStatus,
    ModelRef,
    ModelTestResult,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.entmoot.utils import decode_cursor, encode_cursor
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import PaginatedResponse
from fangorn.warden.client.fastapi import require_platform_admin

router = APIRouter(dependencies=[Depends(require_platform_admin())])


@router.get("/admin/llm/settings")
async def get_llm_settings(
    context: RequestContextDep,
    service: LLMSettingsServiceDep = None,
) -> LLMSettings:
    """Return the platform's current routing policy at its stored revision."""
    try:
        return await service.get()
    except Exception:
        logger.exception("Failed to read LLM settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read LLM settings",
        )


@router.put("/admin/llm/settings")
async def update_llm_settings(
    http_request: Request,
    context: RequestContextDep,
    request: LLMSettingsUpdateRequest,
    service: LLMSettingsServiceDep = None,
    catalog_service: ModelCatalogServiceDep = None,
) -> LLMSettings:
    """Replace the routing policy under optimistic concurrency.

    The update applies only when ``request.expected_revision`` matches the stored
    revision; a mismatch means another admin changed the policy first and is
    reported as a 409 so the caller can re-read and retry rather than clobber.

    Governance is enforced by ``LLMSettingsService.update``, not only in the
    operator UI: a chain the effective policy denies is refused with a 422
    naming each denied model and the deciding rule, so a scripted PUT or a stale
    browser tab cannot park an unroutable chain that only surfaces as a 503 at
    execution time.

    A write that changes ``openai_gateway`` triggers a background discovery
    refresh, same as ``POST /admin/llm/models/refresh``. The change is detected
    atomically in ``LLMSettingsService.update``; this route only starts the
    task, best-effort — a failure to start it is logged, not raised.
    """
    try:
        result = await service.update(request, changed_by=context.principal_id)
    except ModelChainDeniedError as denied:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(denied),
        )
    except RevisionConflictError as conflict:
        logger.warning(
            "Platform LLM policy update conflicted",
            expected_revision=conflict.expected,
            actual_revision=conflict.actual,
            principal_id=context.principal_id,
        )
        raise revision_conflict(conflict) from conflict
    except Exception:
        logger.exception("Failed to update LLM settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update LLM settings",
        )

    if result.gateway_changed:
        try:
            logger.info(
                "openai_compatible gateway changed; triggering discovery refresh",
                principal_id=context.principal_id,
            )
            _trigger_discovery_refresh(http_request, catalog_service)
        except Exception:
            # Policy write already succeeded; don't fail the update for this.
            logger.exception("Failed to trigger discovery refresh after gateway change")
    return result.settings


@router.get("/admin/llm/settings/history")
async def list_llm_settings_history(
    context: RequestContextDep,
    service: LLMSettingsServiceDep = None,
    cursor: str | None = Query(default=None, description="Opaque pagination cursor"),
    limit: int = Query(default=50, ge=1, le=100),
) -> PaginatedResponse[LLMSettingsHistoryEntry]:
    """Return the append-only policy audit history, newest-first."""
    try:
        offset = decode_cursor(cursor)
        rows = await service.history(limit=limit + 1, offset=offset)
    except Exception:
        logger.exception("Failed to list LLM settings history")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list LLM settings history",
        )
    has_more = len(rows) > limit
    page = rows[:limit]
    return PaginatedResponse[LLMSettingsHistoryEntry](
        items=page,
        next_cursor=encode_cursor(offset + limit) if has_more else None,
        has_more=has_more,
    )


@router.get("/admin/llm/models")
async def list_llm_models(
    context: RequestContextDep,
    service: LLMSettingsServiceDep = None,
    selectable: bool = Query(
        default=True,
        description="When true, return only the runnable (selectable) models the "
        "platform can actually invoke; when false, return the full cached "
        "discovery snapshot including unavailable/unselectable entries.",
    ),
) -> list[DiscoveredModel]:
    """List discovered models — selectable-only by default, else the full cache.

    A pure read of the cached discovery snapshot: it never triggers a refresh.
    Discovery probes the deployment's home region by default and fans out
    across every region of the partition only for an all-regions refresh,
    taking tens of seconds either way, so doing it inline would make this
    endpoint (and the operator UI that calls it) hang, and a request timeout
    would leave the caller with nothing. An absent cache returns an empty list
    rather than blocking; the snapshot is populated only by an admin-triggered
    refresh (``POST /admin/llm/models/refresh``), never at startup. Stale
    snapshots remain readable with their stale markers until the next
    triggered refresh.

    Every returned model carries its governance verdict (``policy_action`` and
    the deciding rule's ``policy_match``) evaluated against the stored policy;
    see ``LLMSettingsService.list_models`` for why that verdict is reported
    separately from ``selectable`` rather than folded into it. The verdict lets
    the UI mark a denied model before it is picked; it is not the only line of
    defence — ``PUT /admin/llm/settings`` refuses a chain the effective policy
    denies with a 422, so a stale tab cannot store one.
    """
    try:
        return await service.list_models(selectable=selectable)
    except Exception:
        logger.exception("Failed to list LLM models")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list LLM models",
        )


@router.post("/admin/llm/models/test")
async def test_llm_model(
    ref: ModelRef,
    context: RequestContextDep,
    catalog_service: ModelCatalogServiceDep = None,
) -> ModelTestResult:
    """Probe one model with a minimal real inference and the tool-use contract.

    Runs inline — a bounded handful of provider round-trips (a multi-surface
    provider may try each surface, and retry forced vs. auto tool choice), unlike
    discovery's region fan-out — so the caller waits for the verdict rather than
    polling. A provider rejection is a normal outcome, not an error: the response
    is a 200 carrying ``success: false`` (with ``tool_use_unsupported: true`` when
    the model specifically refused the tool-use contract Entmoot requires). A
    third outcome is inconclusive — the probe truncated at the output-token
    budget before a tool call — also a 200 ``success: false`` but with
    ``tool_use_unsupported`` left false, so the model is not durably marked as
    lacking tool use and can be retried. A
    passing probe normally records verified tool use into the cached discovery
    snapshot, re-deriving the model as selectable; a recorded verdict is
    deliberately carried across future refreshes. The write is best-effort: if a
    discovery refresh holds the catalog lock past a short bound, the probe still
    returns its passing verdict but writes nothing, reported as
    ``verification_persisted: false``. No refresh re-derives a deferred mark, so
    the model stays unselectable until the caller re-probes. Only an internal
    fault (the probe itself raising) is a scrubbed 500 — the raw error never
    reaches the caller.
    """
    try:
        result = await catalog_service.test_model(ref)
    except Exception:
        logger.exception("Failed to test model")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to test model",
        )
    logger.info(
        "LLM model probed",
        principal_id=context.principal_id,
        provider=ref.provider.value,
        model_id=ref.model_id,
        region=ref.region,
        success=result.success,
        verification_persisted=result.verification_persisted,
    )
    return result


async def _run_discovery_refresh(
    catalog_service: IModelCatalogService,
    region_scope: str | None = None,
) -> None:
    """Execute one discovery refresh, reporting its outcome in the logs."""
    try:
        snapshot = await catalog_service.refresh(region_scope=region_scope)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Model catalog discovery failed")
        return
    logger.info(
        "Model catalog discovery completed",
        model_count=len(snapshot.models),
        error_count=len(snapshot.errors),
    )
    if snapshot.errors:
        # Keys are provider / "provider:region"; values are already scrubbed by
        # base.safe_error. Without this, a partially discovered catalog is
        # indistinguishable from a complete one in the pod's logs.
        logger.warning(
            "Model catalog discovery reported provider errors",
            errors=snapshot.errors,
        )


def _trigger_discovery_refresh(
    request: Request,
    catalog_service: IModelCatalogService,
    *,
    region_scope: str | None = None,
) -> bool:
    """Start a background discovery refresh unless one is already in flight.

    Shared by ``trigger_model_discovery`` and the gateway-change path in
    ``update_llm_settings``. Per-replica: a refresh on another replica is
    not visible here.

    Returns:
        True if this call started a new refresh, False if it coalesced onto one
        already in flight.
    """
    task = getattr(request.app.state, "model_catalog_refresh_task", None)
    if task is not None and not task.done():
        return False
    request.app.state.model_catalog_refresh_task = asyncio.create_task(
        _run_discovery_refresh(catalog_service, region_scope),
        name="model-catalog-refresh",
    )
    return True


async def _discovery_status(
    request: Request,
    catalog_service: IModelCatalogService,
) -> ModelDiscoveryStatus:
    task = getattr(request.app.state, "model_catalog_refresh_task", None)
    running = task is not None and not task.done()
    cached = await catalog_service.get_cached_catalog()
    if cached is None:
        return ModelDiscoveryStatus(running=running)
    return ModelDiscoveryStatus(
        running=running,
        refreshed_at=cached.refreshed_at,
        model_count=len(cached.models),
        stale=cached.stale,
        errors=cached.errors,
    )


@router.post(
    "/admin/llm/models/refresh",
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_model_discovery(
    request: Request,
    context: RequestContextDep,
    catalog_service: ModelCatalogServiceDep = None,
    region_scope: Literal["all-regions", "single-region"] | None = Query(
        default=None,
        description="Discovery scope for this refresh only: single-region "
        "probes the deployment's home region, all-regions fans out across "
        "every enabled Bedrock region. Omitted, the default single-region "
        "scope applies.",
    ),
) -> ModelDiscoveryStatus:
    """Start a background discovery refresh and return without waiting.

    Discovery can take tens of seconds (minutes across all regions), so it
    never runs inline — the caller polls the status endpoint. Concurrent
    triggers coalesce onto the refresh already in flight, including its scope.
    Coalescing and the reported ``running`` flag are per-replica: a trigger
    served by a different pod does not see a refresh in flight elsewhere, and
    concurrent refreshes on separate replicas resolve last-write-wins at the
    snapshot store.
    """
    try:
        started = _trigger_discovery_refresh(
            request, catalog_service, region_scope=region_scope
        )
        if started:
            logger.info(
                "Model catalog discovery triggered",
                principal_id=context.principal_id,
                region_scope=region_scope or "configured-default",
            )
        return await _discovery_status(request, catalog_service)
    except Exception:
        logger.exception("Failed to trigger model discovery")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to trigger model discovery",
        )


@router.get("/admin/llm/models/refresh")
async def get_model_discovery_status(
    request: Request,
    context: RequestContextDep,
    catalog_service: ModelCatalogServiceDep = None,
) -> ModelDiscoveryStatus:
    """Report the in-flight refresh and the last persisted snapshot.

    The ``running`` flag reflects only this replica: a poll served by a
    different pod reports ``running: false`` even while another replica is
    mid-refresh. The snapshot fields come from the shared store and are
    consistent across replicas.
    """
    try:
        return await _discovery_status(request, catalog_service)
    except Exception:
        logger.exception("Failed to read model discovery status")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to read model discovery status",
        )

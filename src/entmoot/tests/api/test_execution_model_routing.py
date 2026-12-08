"""Execution submission resolves immutable routes from the platform policy."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from fangorn.entmoot.api.routes.execute import _resolve_model_candidates
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import ExecutionMode
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    LLMSettings,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
)
from fangorn.entmoot.infrastructure.llm.registry import ModelRegistry


def _ref(model_id: str) -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id=model_id,
        region="us-east-1",
    )


def _deps(
    settings: LLMSettings,
    catalog: ModelCatalog | None = None,
) -> SimpleNamespace:
    store = AsyncMock()
    store.get.return_value = settings
    registry = None
    if catalog is not None:
        catalog_service = AsyncMock()
        catalog_service.get_catalog.return_value = catalog
        registry = ModelRegistry(catalog_service, factory=MagicMock())
    return SimpleNamespace(
        config=EntmootConfig(),
        llm_settings_store=store,
        model_registry=registry,
    )


@pytest.mark.asyncio
async def test_platform_route_wins_and_preserves_fallback_order() -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    deps = _deps(
        LLMSettings(
            primary=primary,
            fallbacks=[fallback],
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW),
            revision=1,
        )
    )

    resolved = await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert resolved == [primary, fallback]


@pytest.mark.asyncio
async def test_governance_deny_of_the_primary_yields_503() -> None:
    primary = _ref("primary")
    deps = _deps(
        LLMSettings(
            primary=primary,
            model_policy=ModelGovernancePolicy(
                default_action=ModelPolicyAction.ALLOW,
                rules=[
                    ModelIdPolicyRule(
                        model_id_pattern="primary", action=ModelPolicyAction.DENY
                    )
                ],
            ),
            revision=1,
        )
    )

    with pytest.raises(HTTPException) as excinfo:
        await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert excinfo.value.status_code == 503
    assert excinfo.value.detail["code"] == "LLM_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_denied_primary_falls_through_to_allowed_fallback() -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    deps = _deps(
        LLMSettings(
            primary=primary,
            fallbacks=[fallback],
            model_policy=ModelGovernancePolicy(
                default_action=ModelPolicyAction.ALLOW,
                rules=[
                    ModelIdPolicyRule(
                        model_id_pattern="primary", action=ModelPolicyAction.DENY
                    )
                ],
            ),
            revision=1,
        )
    )

    resolved = await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    # Only the allowed fallback survives, and it is returned verbatim (order
    # preservation the dedupe-then-filter pipeline depends on).
    assert resolved == [fallback]


@pytest.mark.asyncio
async def test_empty_policy_does_not_fall_back_to_static_config() -> None:
    deps = _deps(LLMSettings())

    with pytest.raises(HTTPException) as excinfo:
        await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert excinfo.value.status_code == 503
    assert excinfo.value.detail["code"] == "LLM_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_cached_catalog_filters_unselectable_candidates() -> None:
    primary = _ref("primary")
    catalog = ModelCatalog(
        models=[
            DiscoveredModel(
                ref=primary,
                display_name="Primary",
                provider_name="Bedrock",
                source_type="foundation",
                capabilities=ModelCapabilities(
                    chat=True,
                    streaming=True,
                    tool_use=True,
                ),
                availability=ModelAvailability.AVAILABLE,
                selectable=False,
                discovered_at=datetime.now(UTC),
            )
        ],
        refreshed_at=datetime.now(UTC),
    )
    deps = _deps(
        LLMSettings(
            primary=primary,
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW),
            revision=1,
        ),
        catalog,
    )

    with pytest.raises(HTTPException) as excinfo:
        await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert excinfo.value.detail["code"] == "LLM_NOT_CONFIGURED"


def _catalog_with(ref: ModelRef) -> ModelCatalog:
    return ModelCatalog(
        models=[
            DiscoveredModel(
                ref=ref,
                display_name="Primary",
                provider_name="Bedrock",
                source_type="foundation",
                capabilities=ModelCapabilities(
                    chat=True, seads=True, streaming=True, tool_use=True
                ),
                availability=ModelAvailability.AVAILABLE,
                selectable=True,
                discovered_at=datetime.now(UTC),
            )
        ],
        refreshed_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_resolved_candidate_carries_the_discovered_surface() -> None:
    # The one hop from catalog to create_model: the resolved ref must come back
    # carrying the discovered ref's api_surface, and it matches the operator's
    # surface-less policy ref only because api_surface is excluded from `key`.
    policy_ref = _ref("primary")
    assert policy_ref.api_surface is None
    discovered_ref = policy_ref.model_copy(update={"api_surface": "chat_completions"})
    deps = _deps(
        LLMSettings(
            primary=policy_ref,
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW),
            revision=1,
        ),
        _catalog_with(discovered_ref),
    )

    resolved = await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert len(resolved) == 1
    assert resolved[0].api_surface == "chat_completions"
    assert resolved[0].key == policy_ref.key  # matched despite the surface differing


@pytest.mark.asyncio
async def test_operator_supplied_surface_is_overridden_by_discovery() -> None:
    # An operator can PUT any pattern-valid surface onto the primary; resolution
    # must take the probed surface from the catalog, never the caller's — else an
    # unverified surface reaches create_model and 400s.
    operator_ref = _ref("primary").model_copy(update={"api_surface": "responses"})
    discovered_ref = _ref("primary").model_copy(
        update={"api_surface": "chat_completions"}
    )
    deps = _deps(
        LLMSettings(
            primary=operator_ref,
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW),
            revision=1,
        ),
        _catalog_with(discovered_ref),
    )

    resolved = await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert resolved[0].api_surface == "chat_completions"


@pytest.mark.asyncio
async def test_operator_surface_is_cleared_when_catalog_has_none() -> None:
    # A runtime (single-surface) model records no surface; an operator value must
    # be cleared rather than surviving to the provider.
    operator_ref = _ref("primary").model_copy(update={"api_surface": "responses"})
    discovered_ref = _ref("primary")  # api_surface None
    deps = _deps(
        LLMSettings(
            primary=operator_ref,
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW),
            revision=1,
        ),
        _catalog_with(discovered_ref),
    )

    resolved = await _resolve_model_candidates(deps, mode=ExecutionMode.CHAT)

    assert resolved[0].api_surface is None

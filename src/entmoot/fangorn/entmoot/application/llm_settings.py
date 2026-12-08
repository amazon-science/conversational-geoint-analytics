"""Platform LLM administration use cases.

The platform runs a single, revisioned LLM routing policy (a primary model plus
an ordered fallback chain and a model-id governance policy). This service is the
one place that applies the governance policy to that routing policy: it refuses
to store a chain the effective policy denies, and it annotates discovered models
with the stored policy's verdict. The admin routes translate its outcomes into
HTTP; the executors consume the stored policy through ``filter_allowed_refs``.
"""

from __future__ import annotations

from pydantic import BaseModel

from fangorn.entmoot.domain.interfaces.llm_settings_store import ILLMSettingsStore
from fangorn.entmoot.domain.interfaces.model_catalog import IModelCatalogService
from fangorn.entmoot.domain.model_governance import (
    ModelChainDeniedError,
    explain_denied_refs,
    explain_model_access,
)
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelGovernancePolicy,
)
from fangorn.heartwood.logging import logger


class LLMSettingsUpdateResult(BaseModel):
    """Result of :meth:`LLMSettingsService.update`. ``gateway_changed`` says
    whether ``openai_gateway`` differs from the pre-write value, computed from
    the same read, so the caller needn't re-read to decide on rediscovery."""

    settings: LLMSettings
    gateway_changed: bool


class LLMSettingsService:
    """Read and replace the platform routing policy under governance."""

    def __init__(
        self,
        settings_store: ILLMSettingsStore,
        catalog_service: IModelCatalogService,
    ) -> None:
        self._settings = settings_store
        self._catalog = catalog_service

    async def get(self) -> LLMSettings:
        """Return the platform's current routing policy at its stored revision."""
        return await self._settings.get()

    async def history(
        self, *, limit: int, offset: int
    ) -> list[LLMSettingsHistoryEntry]:
        """Return the append-only policy audit history, newest-first."""
        return await self._settings.history(limit=limit, offset=offset)

    async def update(
        self, request: LLMSettingsUpdateRequest, *, changed_by: str
    ) -> LLMSettingsUpdateResult:
        """Replace the routing policy, refusing a chain governance denies.

        The effective policy is the request's ``model_policy`` when it carries
        one, otherwise the stored policy: ``model_policy`` is retain-on-omit, so
        a chain-only update is governed by what is already stored. That is why
        this check cannot live in the request's own validator.

        The read-then-write race needs no lock: a policy that changed between
        the read and the update moved the revision, so the store's optimistic
        concurrency check refuses the update anyway.

        Args:
            request: The submitted full replacement of the routing policy.
            changed_by: Identity credited with the change in the audit history.

        Returns:
            The persisted settings plus whether ``openai_gateway`` changed
            (computed from the pre-write read, for the caller's rediscovery
            decision).

        Raises:
            ModelChainDeniedError: If the effective policy denies the primary or
                any fallback. Nothing is written.
            RevisionConflictError: If ``request.expected_revision`` does not
                match the stored revision.
        """
        stored = await self._settings.get()
        policy = self._effective_policy(request, stored)
        denied = explain_denied_refs(request.candidates, policy)
        if denied:
            error = ModelChainDeniedError(denied)
            logger.warning(
                "Platform LLM policy update refused by governance",
                principal_id=changed_by,
                denied_model_ids=error.denied_model_ids,
            )
            raise error

        updated = await self._settings.update(request, changed_by=changed_by)
        logger.info(
            "Platform LLM policy updated",
            revision=updated.revision,
            principal_id=changed_by,
            primary_model_id=(
                updated.primary.model_id if updated.primary is not None else None
            ),
            fallback_count=len(updated.fallbacks),
        )
        return LLMSettingsUpdateResult(
            settings=updated,
            gateway_changed=updated.openai_gateway != stored.openai_gateway,
        )

    async def list_models(self, *, selectable: bool) -> list[DiscoveredModel]:
        """List cached discovered models, each carrying the stored policy's verdict.

        A pure read of the cached discovery snapshot: it never triggers a
        refresh, and an absent cache is an empty list. ``selectable`` filters to
        the routes the platform can invoke; governance is the separate question
        of whether it may, reported on every model as ``policy_action`` and the
        deciding rule's ``policy_match``. The two are not folded together: route
        resolution and catalog dedup order on ``selectable``, so a deny must not
        change which route a bare model id resolves to.

        Args:
            selectable: When true, only the runnable models; when false, the
                full snapshot including unavailable entries.

        Returns:
            The annotated models, in catalog order.
        """
        cached = await self._catalog.get_cached_catalog()
        if cached is None:
            return []
        policy = (await self._settings.get()).model_policy
        models = (
            [model for model in cached.models if model.selectable]
            if selectable
            else cached.models
        )
        return [_with_verdict(model, policy) for model in models]

    @staticmethod
    def _effective_policy(
        request: LLMSettingsUpdateRequest, stored: LLMSettings
    ) -> ModelGovernancePolicy:
        if request.model_policy is not None:
            return request.model_policy
        return stored.model_policy


def _with_verdict(
    model: DiscoveredModel, policy: ModelGovernancePolicy
) -> DiscoveredModel:
    """Copy a discovered model with the policy's verdict on it filled in.

    This is the one place a rule becomes a delimited string: the UI's
    ``ruleSelector`` mirrors the joined ``selector`` and matches on it, so the
    joined form is the wire contract. Everything in-process keeps the rule.
    """
    decision = explain_model_access(policy, model.ref)
    policy_match = (
        "|".join(decision.rule.selector) if decision.rule is not None else None
    )
    return model.model_copy(
        update={"policy_action": decision.action, "policy_match": policy_match}
    )


__all__ = ["LLMSettingsService", "LLMSettingsUpdateResult"]

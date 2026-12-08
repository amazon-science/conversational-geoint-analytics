"""Tests for the platform LLM administration use cases.

``LLMSettingsService`` is the one place governance meets the routing policy.
These pin the rules that used to be spread across the admin route:

* **The effective policy** is the request's ``model_policy`` when it carries
  one, otherwise the stored one (``model_policy`` is retain-on-omit).
* **A denied chain is refused before the store is touched**, as
  ``ModelChainDeniedError``, and the refusal is logged with the denied ids.
* **A cleared chain has nothing to govern** and always passes.
* **Listed models carry the stored policy's verdict** as ``policy_action`` and
  the deciding rule's joined selector as ``policy_match``, and ``selectable`` is
  left alone.

The store and catalog are in-memory fakes; no Postgres, no Bedrock.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from fangorn.entmoot.application.llm_settings import LLMSettingsService
from fangorn.entmoot.domain.interfaces.llm_settings_store import RevisionConflictError
from fangorn.entmoot.domain.model_governance import ModelChainDeniedError
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    LLMSettings,
    LLMSettingsHistoryEntry,
    LLMSettingsUpdateRequest,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
    OpenAIGatewayConfig,
)


def _ref(model_id: str = "us.anthropic.claude-sonnet-4-6") -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME, model_id=model_id, region="us-east-1"
    )


def _allow_all() -> ModelGovernancePolicy:
    return ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)


def _deny_all() -> ModelGovernancePolicy:
    return ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)


def _deny(pattern: str) -> ModelGovernancePolicy:
    return ModelGovernancePolicy(
        default_action=ModelPolicyAction.ALLOW,
        rules=[
            ModelIdPolicyRule(model_id_pattern=pattern, action=ModelPolicyAction.DENY)
        ],
    )


def _discovered(
    model_id: str = "us.anthropic.claude-sonnet-4-6", *, selectable: bool = True
) -> DiscoveredModel:
    return DiscoveredModel(
        ref=_ref(model_id),
        display_name=model_id,
        provider_name="Anthropic",
        source_type="inference_profile",
        capabilities=ModelCapabilities(chat=True, streaming=True, tool_use=True),
        availability=ModelAvailability.AVAILABLE,
        selectable=selectable,
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _catalog(*models: DiscoveredModel) -> ModelCatalog:
    return ModelCatalog(
        models=list(models), refreshed_at=datetime(2026, 1, 1, tzinfo=UTC)
    )


class FakeSettingsStore:
    def __init__(
        self,
        policy: ModelGovernancePolicy,
        *,
        primary: ModelRef | None = None,
        openai_gateway: OpenAIGatewayConfig | None = None,
        history: list[LLMSettingsHistoryEntry] | None = None,
        conflict: RevisionConflictError | None = None,
    ) -> None:
        self.settings = LLMSettings(
            primary=primary or _ref(),
            model_policy=policy,
            openai_gateway=openai_gateway,
            revision=1,
        )
        self._history = history or []
        self._conflict = conflict
        self.update_calls: list[tuple[LLMSettingsUpdateRequest, str]] = []

    async def get(self) -> LLMSettings:
        return self.settings

    async def update(
        self, request: LLMSettingsUpdateRequest, *, changed_by: str
    ) -> LLMSettings:
        self.update_calls.append((request, changed_by))
        if self._conflict is not None:
            raise self._conflict
        self.settings = LLMSettings(
            primary=request.primary,
            fallbacks=request.fallbacks,
            model_policy=(
                request.model_policy
                if request.model_policy is not None
                else self.settings.model_policy
            ),
            # Retain on omit, clear on explicit null, mirroring the real store.
            openai_gateway=(
                request.openai_gateway
                if "openai_gateway" in request.model_fields_set
                else self.settings.openai_gateway
            ),
            revision=request.expected_revision + 1,
            updated_by=changed_by,
        )
        return self.settings

    async def history(
        self, *, limit: int, offset: int
    ) -> list[LLMSettingsHistoryEntry]:
        return self._history[offset : offset + limit]


class FakeCatalogService:
    def __init__(self, catalog: ModelCatalog | None) -> None:
        self._catalog = catalog

    async def get_cached_catalog(self) -> ModelCatalog | None:
        return self._catalog


def _service(
    store: FakeSettingsStore, catalog: ModelCatalog | None = None
) -> LLMSettingsService:
    return LLMSettingsService(store, FakeCatalogService(catalog))


_UNSET = object()


def _request(
    primary: ModelRef | None,
    *fallbacks: ModelRef,
    model_policy: ModelGovernancePolicy | None = None,
    gateway: OpenAIGatewayConfig | None | object = _UNSET,
) -> LLMSettingsUpdateRequest:
    kwargs: dict = {
        "expected_revision": 1,
        "primary": primary,
        "fallbacks": list(fallbacks),
        "model_policy": model_policy,
        "confirm_clear": primary is None,
    }
    # Only set openai_gateway when the caller passed one, so an omitted gateway
    # exercises retain-on-omit rather than clear-on-explicit-null.
    if gateway is not _UNSET:
        kwargs["openai_gateway"] = gateway
    return LLMSettingsUpdateRequest(**kwargs)


class TestReads:
    @pytest.mark.asyncio
    async def test_get_returns_the_stored_settings(self) -> None:
        store = FakeSettingsStore(_allow_all())

        assert await _service(store).get() is store.settings

    @pytest.mark.asyncio
    async def test_history_passes_the_page_through(self) -> None:
        entries = [
            LLMSettingsHistoryEntry(
                id=i,
                revision=i,
                primary=_ref(),
                action="update",
                changed_at=datetime(2026, 1, 1, tzinfo=UTC),
                changed_by="admin-1",
            )
            for i in (3, 2, 1)
        ]
        store = FakeSettingsStore(_allow_all(), history=entries)

        page = await _service(store).history(limit=2, offset=1)

        assert [entry.id for entry in page] == [2, 1]


class TestUpdateGovernance:
    @pytest.mark.asyncio
    async def test_a_denied_primary_is_refused_before_the_store_is_written(
        self,
    ) -> None:
        store = FakeSettingsStore(_deny("us.meta.*"))

        with pytest.raises(ModelChainDeniedError) as excinfo:
            await _service(store).update(
                _request(_ref("us.meta.llama-3")), changed_by="admin-1"
            )

        assert excinfo.value.denied_model_ids == ["us.meta.llama-3"]
        assert "denied by rule us.meta.*" in str(excinfo.value)
        assert store.update_calls == []

    @pytest.mark.asyncio
    async def test_a_denied_fallback_is_refused_too(self) -> None:
        store = FakeSettingsStore(_deny("us.meta.*"))

        with pytest.raises(ModelChainDeniedError) as excinfo:
            await _service(store).update(
                _request(_ref(), _ref("us.meta.llama-3")), changed_by="admin-1"
            )

        assert excinfo.value.denied_model_ids == ["us.meta.llama-3"]
        assert store.update_calls == []

    @pytest.mark.asyncio
    async def test_the_refusal_is_logged_with_the_denied_ids(self) -> None:
        store = FakeSettingsStore(_deny("us.meta.*"))

        with (
            patch("fangorn.entmoot.application.llm_settings.logger") as mock_logger,
            pytest.raises(ModelChainDeniedError),
        ):
            await _service(store).update(
                _request(_ref("us.meta.llama-3")), changed_by="admin-1"
            )

        mock_logger.warning.assert_called_once()
        kwargs = mock_logger.warning.call_args.kwargs
        assert kwargs["principal_id"] == "admin-1"
        assert kwargs["denied_model_ids"] == ["us.meta.llama-3"]
        mock_logger.info.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_omitted_policy_is_judged_by_the_stored_one(self) -> None:
        # model_policy is retain-on-omit, so a chain-only update is governed by
        # what is already stored.
        store = FakeSettingsStore(_deny("us.meta.*"))

        with pytest.raises(ModelChainDeniedError):
            await _service(store).update(
                _request(_ref("us.meta.llama-3")), changed_by="admin-1"
            )
        updated = await _service(store).update(
            _request(_ref("us.anthropic.claude-opus-4-5")), changed_by="admin-1"
        )

        assert updated.settings.primary is not None
        assert updated.settings.primary.model_id == "us.anthropic.claude-opus-4-5"

    @pytest.mark.asyncio
    async def test_a_submitted_policy_that_allows_the_chain_wins(self) -> None:
        # The bootstrap shape: one update carries the primary AND the policy
        # that allows it. Judging it against the stored deny-all policy would
        # make the platform unbootstrappable.
        store = FakeSettingsStore(_deny_all())
        allowing = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern=_ref().model_id, action=ModelPolicyAction.ALLOW
                )
            ],
        )

        updated = await _service(store).update(
            _request(_ref(), model_policy=allowing), changed_by="admin-1"
        )

        assert updated.settings.revision == 2
        assert updated.settings.model_policy == allowing

    @pytest.mark.asyncio
    async def test_a_submitted_policy_that_denies_the_chain_loses(self) -> None:
        # The converse: a stored allow-all does not rescue a request whose own
        # policy would deny the chain it submits.
        store = FakeSettingsStore(_allow_all())

        with pytest.raises(ModelChainDeniedError):
            await _service(store).update(
                _request(_ref(), model_policy=_deny_all()), changed_by="admin-1"
            )

        assert store.update_calls == []

    @pytest.mark.asyncio
    async def test_clearing_the_chain_is_unaffected_by_governance(self) -> None:
        # An empty chain has nothing to govern: deny-all must not block a
        # confirmed clear, which is the only way out of a bad chain.
        store = FakeSettingsStore(_deny_all())

        updated = await _service(store).update(_request(None), changed_by="admin-1")

        assert updated.settings.primary is None
        assert len(store.update_calls) == 1

    @pytest.mark.asyncio
    async def test_governance_is_checked_before_the_revision(self) -> None:
        store = FakeSettingsStore(
            _deny_all(), conflict=RevisionConflictError(expected=1, actual=3)
        )

        with pytest.raises(ModelChainDeniedError):
            await _service(store).update(_request(_ref()), changed_by="admin-1")

        assert store.update_calls == []

    @pytest.mark.asyncio
    async def test_a_revision_conflict_propagates_from_the_store(self) -> None:
        store = FakeSettingsStore(
            _allow_all(), conflict=RevisionConflictError(expected=1, actual=3)
        )

        with pytest.raises(RevisionConflictError):
            await _service(store).update(_request(_ref()), changed_by="admin-1")


class TestUpdateSuccess:
    @pytest.mark.asyncio
    async def test_credits_the_principal_and_logs_the_new_revision(self) -> None:
        store = FakeSettingsStore(_allow_all())

        with patch("fangorn.entmoot.application.llm_settings.logger") as mock_logger:
            updated = await _service(store).update(
                _request(_ref("us.anthropic.claude-opus-4-5"), _ref()),
                changed_by="admin-1",
            )

        assert updated.settings.revision == 2
        assert updated.settings.updated_by == "admin-1"
        assert store.update_calls[0][1] == "admin-1"
        mock_logger.info.assert_called_once()
        kwargs = mock_logger.info.call_args.kwargs
        assert kwargs["revision"] == 2
        assert kwargs["principal_id"] == "admin-1"
        assert kwargs["primary_model_id"] == "us.anthropic.claude-opus-4-5"
        assert kwargs["fallback_count"] == 1
        mock_logger.warning.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_clear_logs_no_primary(self) -> None:
        store = FakeSettingsStore(_allow_all())

        with patch("fangorn.entmoot.application.llm_settings.logger") as mock_logger:
            await _service(store).update(_request(None), changed_by="admin-1")

        kwargs = mock_logger.info.call_args.kwargs
        assert kwargs["primary_model_id"] is None
        assert kwargs["fallback_count"] == 0

    @pytest.mark.asyncio
    async def test_gateway_changed_false_when_gateway_untouched(self) -> None:
        store = FakeSettingsStore(_allow_all())

        result = await _service(store).update(
            _request(_ref("us.anthropic.claude-opus-4-5")), changed_by="admin-1"
        )

        assert result.gateway_changed is False

    @pytest.mark.asyncio
    async def test_gateway_changed_true_when_gateway_set(self) -> None:
        store = FakeSettingsStore(_allow_all())
        gateway = OpenAIGatewayConfig(base_url="https://gw.example/v1")

        result = await _service(store).update(
            _request(_ref(), gateway=gateway), changed_by="admin-1"
        )

        assert result.settings.openai_gateway == gateway
        assert result.gateway_changed is True

    @pytest.mark.asyncio
    async def test_gateway_changed_false_when_resubmitted_unchanged(self) -> None:
        gateway = OpenAIGatewayConfig(base_url="https://gw.example/v1")
        store = FakeSettingsStore(_allow_all(), openai_gateway=gateway)

        result = await _service(store).update(
            _request(_ref(), gateway=gateway), changed_by="admin-1"
        )

        assert result.gateway_changed is False

    @pytest.mark.asyncio
    async def test_gateway_changed_true_when_cleared(self) -> None:
        gateway = OpenAIGatewayConfig(base_url="https://gw.example/v1")
        store = FakeSettingsStore(_allow_all(), openai_gateway=gateway)

        result = await _service(store).update(
            _request(_ref(), gateway=None), changed_by="admin-1"
        )

        assert result.settings.openai_gateway is None
        assert result.gateway_changed is True


class TestListModels:
    @pytest.mark.asyncio
    async def test_an_absent_cache_is_an_empty_list(self) -> None:
        service = _service(FakeSettingsStore(_allow_all()), catalog=None)

        assert await service.list_models(selectable=True) == []
        assert await service.list_models(selectable=False) == []

    @pytest.mark.asyncio
    async def test_selectable_filters_the_snapshot(self) -> None:
        catalog = _catalog(
            _discovered(), _discovered("us.anthropic.claude-legacy", selectable=False)
        )
        service = _service(FakeSettingsStore(_allow_all()), catalog)

        runnable = await service.list_models(selectable=True)
        everything = await service.list_models(selectable=False)

        assert [m.ref.model_id for m in runnable] == ["us.anthropic.claude-sonnet-4-6"]
        assert {m.ref.model_id for m in everything} == {
            "us.anthropic.claude-sonnet-4-6",
            "us.anthropic.claude-legacy",
        }

    @pytest.mark.asyncio
    async def test_a_matching_rule_denies_and_names_its_joined_selector(
        self,
    ) -> None:
        service = _service(
            FakeSettingsStore(_deny("us.meta.*")),
            _catalog(_discovered(), _discovered("us.meta.llama-3")),
        )

        verdicts = {
            m.ref.model_id: (m.policy_action, m.policy_match)
            for m in await service.list_models(selectable=True)
        }

        assert verdicts["us.anthropic.claude-sonnet-4-6"] == (
            ModelPolicyAction.ALLOW,
            None,
        )
        # The joined selector is the wire contract the UI's ruleSelector matches.
        assert verdicts["us.meta.llama-3"] == (
            ModelPolicyAction.DENY,
            "us.meta.*||||",
        )

    @pytest.mark.asyncio
    async def test_a_default_denial_has_no_selector_to_name(self) -> None:
        service = _service(FakeSettingsStore(_deny_all()), _catalog(_discovered()))

        [model] = await service.list_models(selectable=True)

        assert model.policy_action is ModelPolicyAction.DENY
        assert model.policy_match is None

    @pytest.mark.asyncio
    async def test_a_denied_model_stays_selectable(self) -> None:
        # Governance is not folded into selectable: route resolution and
        # catalog dedup order on it.
        service = _service(FakeSettingsStore(_deny_all()), _catalog(_discovered()))

        [model] = await service.list_models(selectable=True)

        assert model.selectable is True
        assert model.policy_action is ModelPolicyAction.DENY

    @pytest.mark.asyncio
    async def test_the_full_snapshot_is_annotated_too(self) -> None:
        service = _service(
            FakeSettingsStore(_deny("*legacy*")),
            _catalog(
                _discovered(),
                _discovered("us.anthropic.claude-legacy", selectable=False),
            ),
        )

        verdicts = {
            m.ref.model_id: m.policy_action
            for m in await service.list_models(selectable=False)
        }

        assert verdicts == {
            "us.anthropic.claude-sonnet-4-6": ModelPolicyAction.ALLOW,
            "us.anthropic.claude-legacy": ModelPolicyAction.DENY,
        }

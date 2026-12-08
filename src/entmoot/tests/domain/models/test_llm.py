"""Validators on the platform LLM governance and settings models.

These models are staged ahead of their consumers (policy and routing), so their
raise-on-invalid logic is not exercised indirectly by the catalog or routing
suites. This module pins each validator branch directly.
"""

import pytest
from pydantic import ValidationError

from fangorn.entmoot.domain.models.llm import (
    OPENAI_COMPATIBLE_REGION,
    LLMProvider,
    LLMSettings,
    LLMSettingsUpdateRequest,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
    ModelRoutingScope,
    OpenAIGatewayConfig,
)


def _ref(
    model_id: str = "anthropic.claude-sonnet-4-6", region: str = "us-east-1"
) -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id=model_id,
        region=region,
    )


class TestModelIdPolicyRulePattern:
    def test_accepts_aws_model_id_characters_with_wildcards(self) -> None:
        rule = ModelIdPolicyRule(
            model_id_pattern="us.anthropic.claude-*:0?",
            action=ModelPolicyAction.ALLOW,
        )
        assert rule.model_id_pattern == "us.anthropic.claude-*:0?"

    def test_rejects_characters_outside_the_allowed_set(self) -> None:
        with pytest.raises(ValidationError, match="AWS model-ID characters"):
            ModelIdPolicyRule(
                model_id_pattern="claude;rm -rf",
                action=ModelPolicyAction.DENY,
            )


class TestModelIdPolicyRuleDescribe:
    """A rule renders the way an operator wrote it, mirroring the UI's describeRule."""

    @pytest.mark.parametrize(
        ("rule", "expected"),
        [
            (
                ModelIdPolicyRule(
                    model_id_pattern="us.meta.*", action=ModelPolicyAction.DENY
                ),
                "us.meta.*",
            ),
            (
                ModelIdPolicyRule(
                    model_id_pattern="us.meta.*",
                    action=ModelPolicyAction.DENY,
                    provider=LLMProvider.BEDROCK_RUNTIME,
                ),
                "us.meta.* [bedrock_runtime]",
            ),
            (
                ModelIdPolicyRule(
                    model_id_pattern="us.meta.*",
                    action=ModelPolicyAction.DENY,
                    routing_scope=ModelRoutingScope.REGIONAL,
                    region="us-east-1",
                ),
                "us.meta.* [regional, us-east-1]",
            ),
            (
                ModelIdPolicyRule(
                    model_id_pattern="*",
                    action=ModelPolicyAction.DENY,
                    geography="global",
                ),
                "* [global]",
            ),
        ],
    )
    def test_drops_unset_qualifiers(self, rule: ModelIdPolicyRule, expected: str):
        assert rule.describe() == expected

    def test_never_renders_the_positional_selector(self) -> None:
        rule = ModelIdPolicyRule(
            model_id_pattern="us.meta.*", action=ModelPolicyAction.DENY
        )
        assert "|".join(rule.selector) == "us.meta.*||||"
        assert "|" not in rule.describe()


class TestModelGovernancePolicyUniqueSelectors:
    def test_distinct_selectors_are_accepted(self) -> None:
        policy = ModelGovernancePolicy(
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*", action=ModelPolicyAction.ALLOW
                ),
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*",
                    action=ModelPolicyAction.DENY,
                    region="us-east-1",
                ),
            ]
        )
        assert len(policy.rules) == 2

    def test_duplicate_selector_is_rejected(self) -> None:
        # Same selector identity (pattern + provider + scope + geography + region)
        # even though the action differs.
        with pytest.raises(ValidationError, match="duplicate a selector"):
            ModelGovernancePolicy(
                rules=[
                    ModelIdPolicyRule(
                        model_id_pattern="anthropic.*", action=ModelPolicyAction.ALLOW
                    ),
                    ModelIdPolicyRule(
                        model_id_pattern="anthropic.*", action=ModelPolicyAction.DENY
                    ),
                ]
            )


class TestLLMSettingsUniqueChain:
    def test_candidates_are_primary_then_fallbacks(self) -> None:
        primary = _ref("anthropic.claude-sonnet-4-6")
        fallback = _ref("anthropic.claude-haiku-4-5")
        settings = LLMSettings(primary=primary, fallbacks=[fallback])
        assert settings.candidates == [primary, fallback]

    def test_empty_chain_has_no_candidates(self) -> None:
        assert LLMSettings().candidates == []

    def test_duplicate_model_across_chain_is_rejected(self) -> None:
        ref = _ref("anthropic.claude-sonnet-4-6")
        with pytest.raises(ValidationError, match="duplicate models"):
            LLMSettings(primary=ref, fallbacks=[ref])


class TestOpenAIGatewayConfig:
    def test_defaults_to_none_leaving_env_config_in_charge(self) -> None:
        assert LLMSettings().openai_gateway is None

    def test_round_trips_through_an_update_request(self) -> None:
        gateway = OpenAIGatewayConfig(
            base_url="https://litellm.example/v1", model_ids=["gemma-3-27b-it"]
        )
        request = LLMSettingsUpdateRequest(
            expected_revision=0, openai_gateway=gateway, confirm_clear=True
        )
        assert request.openai_gateway == gateway

    def test_requires_a_non_empty_base_url(self) -> None:
        with pytest.raises(ValidationError):
            OpenAIGatewayConfig(base_url="")

    def test_model_ids_default_to_empty_deferring_to_models_listing(self) -> None:
        assert (
            OpenAIGatewayConfig(base_url="https://litellm.example/v1").model_ids == []
        )


class TestLLMSettingsUpdateRequest:
    def test_valid_replacement_is_accepted(self) -> None:
        request = LLMSettingsUpdateRequest(
            expected_revision=3,
            primary=_ref("anthropic.claude-sonnet-4-6"),
            fallbacks=[_ref("anthropic.claude-haiku-4-5")],
        )
        assert request.expected_revision == 3

    def test_fallbacks_without_primary_are_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Fallbacks require a primary"):
            LLMSettingsUpdateRequest(
                expected_revision=0,
                primary=None,
                fallbacks=[_ref("anthropic.claude-haiku-4-5")],
            )

    def test_duplicate_chain_surfaces_through_nested_settings_validation(self) -> None:
        ref = _ref("anthropic.claude-sonnet-4-6")
        with pytest.raises(ValidationError, match="duplicate models"):
            LLMSettingsUpdateRequest(
                expected_revision=1,
                primary=ref,
                fallbacks=[ref],
            )

    def test_candidates_is_primary_then_fallbacks(self) -> None:
        primary = _ref("anthropic.claude-sonnet-4-6")
        fallback = _ref("anthropic.claude-haiku-4-5")
        request = LLMSettingsUpdateRequest(
            expected_revision=1, primary=primary, fallbacks=[fallback]
        )
        assert request.candidates == [primary, fallback]

    def test_candidates_is_empty_on_a_confirmed_clear(self) -> None:
        request = LLMSettingsUpdateRequest(
            expected_revision=1, primary=None, confirm_clear=True
        )
        assert request.candidates == []


class TestModelRefKey:
    def test_api_surface_is_excluded_from_key(self) -> None:
        # Surface is an invocation detail, not identity: a probed ref and the
        # surface-less operator ref for the same model must share a key so the
        # operator ref resolves to its discovered counterpart.
        bare = _ref("openai.gpt-5")
        with_surface = bare.model_copy(update={"api_surface": "chat_completions"})

        assert with_surface.api_surface == "chat_completions"
        assert with_surface.key == bare.key

    def test_key_covers_provider_region_project_and_model(self) -> None:
        ref = ModelRef(
            provider=LLMProvider.BEDROCK_MANTLE,
            model_id="openai.gpt-5",
            region="us-west-2",
            project_id="proj-1",
        )
        assert ref.key == "bedrock_mantle|us-west-2|proj-1|openai.gpt-5"

    def test_invalid_api_surface_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ModelRef(
                provider=LLMProvider.BEDROCK_MANTLE,
                model_id="openai.gpt-5",
                region="us-west-2",
                api_surface="Not A Surface!",
            )


class TestOpenAICompatibleAdminControls:
    """An administrator can select and govern an OpenAI-compatible gateway
    model — these validate the admin-facing domain models with the provider
    and its non-AWS region sentinel.
    """

    def _openai_ref(self, model_id: str = "gemma-3-27b-it") -> ModelRef:
        return ModelRef(
            provider=LLMProvider.OPENAI_COMPATIBLE,
            model_id=model_id,
            region=OPENAI_COMPATIBLE_REGION,
        )

    def test_model_ref_accepts_the_non_aws_region_sentinel(self) -> None:
        ref = self._openai_ref()
        assert ref.provider is LLMProvider.OPENAI_COMPATIBLE
        assert ref.region == OPENAI_COMPATIBLE_REGION
        assert (
            ref.key == f"openai_compatible|{OPENAI_COMPATIBLE_REGION}||gemma-3-27b-it"
        )

    def test_admin_can_set_an_openai_model_as_primary(self) -> None:
        request = LLMSettingsUpdateRequest(
            expected_revision=0,
            primary=self._openai_ref(),
            fallbacks=[self._openai_ref("gemma-3-12b-it")],
        )
        settings = LLMSettings(primary=request.primary, fallbacks=request.fallbacks)
        assert settings.candidates[0].provider is LLMProvider.OPENAI_COMPATIBLE

    def test_governance_rule_allows_the_openai_provider_and_sentinel(self) -> None:
        policy = ModelGovernancePolicy(
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="gemma-*",
                    action=ModelPolicyAction.ALLOW,
                    provider=LLMProvider.OPENAI_COMPATIBLE,
                    region=OPENAI_COMPATIBLE_REGION,
                )
            ]
        )
        rule = policy.rules[0]
        assert rule.provider is LLMProvider.OPENAI_COMPATIBLE
        assert rule.region == OPENAI_COMPATIBLE_REGION


class TestModelRefProviderRegionPairing:
    """A ModelRef's provider and region must belong to the same universe.

    A cross-product ref would validate yet name a model no catalog can ever
    hold, failing every execution with ModelNotDiscoveredError instead of at
    configuration time.
    """

    def test_aws_provider_with_aws_region_is_accepted(self) -> None:
        ref = ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id="anthropic.claude-sonnet-4-6",
            region="us-east-1",
        )
        assert ref.region == "us-east-1"

    def test_openai_provider_with_sentinel_is_accepted(self) -> None:
        ref = ModelRef(
            provider=LLMProvider.OPENAI_COMPATIBLE,
            model_id="gemma-3-27b-it",
            region=OPENAI_COMPATIBLE_REGION,
        )
        assert ref.region == OPENAI_COMPATIBLE_REGION

    def test_openai_provider_with_aws_region_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="requires region"):
            ModelRef(
                provider=LLMProvider.OPENAI_COMPATIBLE,
                model_id="gemma-3-27b-it",
                region="us-east-1",
            )

    @pytest.mark.parametrize(
        "provider",
        [LLMProvider.BEDROCK_RUNTIME, LLMProvider.BEDROCK_MANTLE],
    )
    def test_aws_provider_with_sentinel_region_is_rejected(
        self, provider: LLMProvider
    ) -> None:
        with pytest.raises(ValidationError, match="only valid for provider"):
            ModelRef(
                provider=provider,
                model_id="anthropic.claude-sonnet-4-6",
                region=OPENAI_COMPATIBLE_REGION,
            )

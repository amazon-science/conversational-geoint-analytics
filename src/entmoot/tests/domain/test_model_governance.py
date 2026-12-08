"""Tests for pure model-access governance evaluation.

Exercises ``evaluate_model_access`` — ordered first-match semantics, the
unmatched default, each filter dimension narrowing a match, and glob patterns —
and ``explain_model_access``, which adds the deciding rule itself so a
caller can tell an operator which contract applied. ``explain_denied_refs`` and
``ModelChainDeniedError`` build on those to judge a whole routing chain.
"""

import pytest

from fangorn.entmoot.domain.model_governance import (
    ModelChainDeniedError,
    evaluate_model_access,
    explain_denied_refs,
    explain_model_access,
)
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    ModelAccessDecision,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
    ModelRoutingScope,
)


def _ref(
    model_id: str = "anthropic.claude-sonnet-4-6",
    *,
    provider: LLMProvider = LLMProvider.BEDROCK_RUNTIME,
    region: str = "us-east-1",
    routing_scope: ModelRoutingScope = ModelRoutingScope.REGIONAL,
    geography: str | None = None,
) -> ModelRef:
    return ModelRef(
        provider=provider,
        model_id=model_id,
        region=region,
        routing_scope=routing_scope,
        geography=geography,
    )


class TestFirstMatchWins:
    def test_first_matching_rule_wins_over_later_match(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*",
                    action=ModelPolicyAction.ALLOW,
                ),
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.claude-*",
                    action=ModelPolicyAction.DENY,
                ),
            ],
        )
        assert evaluate_model_access(policy, _ref()) == ModelPolicyAction.ALLOW


class TestDefaultAction:
    def test_empty_rules_returns_default_action(self) -> None:
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)
        assert evaluate_model_access(policy, _ref()) == ModelPolicyAction.ALLOW

    def test_no_rule_matches_returns_default_action(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="meta.*",
                    action=ModelPolicyAction.ALLOW,
                ),
            ],
        )
        assert evaluate_model_access(policy, _ref()) == ModelPolicyAction.DENY


class TestFilterDimensions:
    def test_provider_filter_narrows_match(self) -> None:
        rule = ModelIdPolicyRule(
            model_id_pattern="anthropic.*",
            action=ModelPolicyAction.ALLOW,
            provider=LLMProvider.BEDROCK_MANTLE,
        )
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY, rules=[rule]
        )
        # Ref provider differs from the rule's filter -> no match -> default.
        assert (
            evaluate_model_access(policy, _ref(provider=LLMProvider.BEDROCK_RUNTIME))
            == ModelPolicyAction.DENY
        )
        # Ref provider matches the filter -> rule applies.
        assert (
            evaluate_model_access(policy, _ref(provider=LLMProvider.BEDROCK_MANTLE))
            == ModelPolicyAction.ALLOW
        )

    def test_routing_scope_filter_narrows_match(self) -> None:
        rule = ModelIdPolicyRule(
            model_id_pattern="anthropic.*",
            action=ModelPolicyAction.ALLOW,
            routing_scope=ModelRoutingScope.CRIS,
        )
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY, rules=[rule]
        )
        assert (
            evaluate_model_access(
                policy, _ref(routing_scope=ModelRoutingScope.REGIONAL)
            )
            == ModelPolicyAction.DENY
        )
        assert (
            evaluate_model_access(policy, _ref(routing_scope=ModelRoutingScope.CRIS))
            == ModelPolicyAction.ALLOW
        )

    def test_geography_filter_narrows_match(self) -> None:
        rule = ModelIdPolicyRule(
            model_id_pattern="anthropic.*",
            action=ModelPolicyAction.ALLOW,
            geography="eu",
        )
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY, rules=[rule]
        )
        assert (
            evaluate_model_access(policy, _ref(geography="us"))
            == ModelPolicyAction.DENY
        )
        assert (
            evaluate_model_access(policy, _ref(geography="eu"))
            == ModelPolicyAction.ALLOW
        )

    def test_region_filter_narrows_match(self) -> None:
        rule = ModelIdPolicyRule(
            model_id_pattern="anthropic.*",
            action=ModelPolicyAction.ALLOW,
            region="eu-west-1",
        )
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY, rules=[rule]
        )
        assert (
            evaluate_model_access(policy, _ref(region="us-east-1"))
            == ModelPolicyAction.DENY
        )
        assert (
            evaluate_model_access(policy, _ref(region="eu-west-1"))
            == ModelPolicyAction.ALLOW
        )

    def test_broad_rule_after_narrow_rule_catches_the_remainder(self) -> None:
        # A narrow region-scoped DENY, then a broad ALLOW: refs outside the
        # narrow region fall through to the broad rule.
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*",
                    action=ModelPolicyAction.DENY,
                    region="eu-west-1",
                ),
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*",
                    action=ModelPolicyAction.ALLOW,
                ),
            ],
        )
        assert (
            evaluate_model_access(policy, _ref(region="eu-west-1"))
            == ModelPolicyAction.DENY
        )
        assert (
            evaluate_model_access(policy, _ref(region="us-east-1"))
            == ModelPolicyAction.ALLOW
        )


class TestGlobPatterns:
    def test_prefix_glob_matches(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*",
                    action=ModelPolicyAction.ALLOW,
                ),
            ],
        )
        assert (
            evaluate_model_access(policy, _ref("anthropic.claude-haiku-4-5"))
            == ModelPolicyAction.ALLOW
        )
        assert (
            evaluate_model_access(policy, _ref("meta.llama-3"))
            == ModelPolicyAction.DENY
        )

    def test_substring_glob_matches(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="*haiku*",
                    action=ModelPolicyAction.DENY,
                ),
            ],
        )
        assert (
            evaluate_model_access(policy, _ref("anthropic.claude-haiku-4-5"))
            == ModelPolicyAction.DENY
        )
        assert (
            evaluate_model_access(policy, _ref("anthropic.claude-sonnet-4-6"))
            == ModelPolicyAction.ALLOW
        )

    def test_cris_prefixed_glob_matches(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="us.anthropic.claude-*",
                    action=ModelPolicyAction.ALLOW,
                ),
            ],
        )
        assert (
            evaluate_model_access(policy, _ref("us.anthropic.claude-sonnet-4-6"))
            == ModelPolicyAction.ALLOW
        )
        assert (
            evaluate_model_access(policy, _ref("anthropic.claude-sonnet-4-6"))
            == ModelPolicyAction.DENY
        )


class TestExplainModelAccess:
    """The verdict plus the rule object that produced it."""

    def test_names_the_first_matching_rule_not_a_later_one(self) -> None:
        # Both rules match; first-match means the allow decides, so the deny
        # must not be the rule reported.
        allow = ModelIdPolicyRule(
            model_id_pattern="anthropic.*",
            action=ModelPolicyAction.ALLOW,
        )
        deny = ModelIdPolicyRule(model_id_pattern="*", action=ModelPolicyAction.DENY)
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[allow, deny],
        )

        decision = explain_model_access(policy, _ref())

        assert decision.action == ModelPolicyAction.ALLOW
        assert decision.rule == allow

    def test_the_rule_carries_every_narrowed_dimension(self) -> None:
        narrowed = ModelIdPolicyRule(
            model_id_pattern="anthropic.*",
            action=ModelPolicyAction.DENY,
            provider=LLMProvider.BEDROCK_RUNTIME,
            routing_scope=ModelRoutingScope.REGIONAL,
            region="us-east-1",
        )
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[narrowed],
        )

        decision = explain_model_access(policy, _ref())

        assert decision.action == ModelPolicyAction.DENY
        assert decision.rule == narrowed
        # The caller gets the rule, so every narrowed dimension is reachable —
        # including the joined selector identity the admin listing puts on the
        # wire, which no longer has to be recovered by parsing.
        assert decision.rule is not None
        assert "|".join(decision.rule.selector) == (
            "anthropic.*|bedrock_runtime|regional||us-east-1"
        )

    def test_the_default_decides_with_nothing_to_name(self) -> None:
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)

        decision = explain_model_access(policy, _ref())

        assert decision.action == ModelPolicyAction.DENY
        assert decision.rule is None

    def test_a_non_matching_rule_leaves_the_default_unattributed(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="meta.*", action=ModelPolicyAction.DENY
                ),
            ],
        )

        decision = explain_model_access(policy, _ref())

        assert decision.action == ModelPolicyAction.ALLOW
        assert decision.rule is None

    def test_the_verdict_agrees_with_evaluate_model_access(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*",
                    action=ModelPolicyAction.ALLOW,
                ),
            ],
        )
        for ref in (_ref(), _ref("meta.llama-3")):
            assert explain_model_access(policy, ref).action == evaluate_model_access(
                policy, ref
            )


def _deny(pattern: str) -> ModelGovernancePolicy:
    return ModelGovernancePolicy(
        default_action=ModelPolicyAction.ALLOW,
        rules=[
            ModelIdPolicyRule(model_id_pattern=pattern, action=ModelPolicyAction.DENY)
        ],
    )


class TestExplainDeniedRefs:
    """The complement of filter_allowed_refs: what fails, and why, in order."""

    def test_an_allowed_chain_has_no_denials(self) -> None:
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)

        assert explain_denied_refs([_ref(), _ref("meta.llama-3")], policy) == []

    def test_reports_each_denied_member_in_chain_order(self) -> None:
        policy = _deny("meta.*")
        chain = [_ref("meta.llama-3"), _ref(), _ref("meta.llama-4")]

        denied = explain_denied_refs(chain, policy)

        assert [ref.model_id for ref, _ in denied] == [
            "meta.llama-3",
            "meta.llama-4",
        ]
        assert all(
            decision
            == ModelAccessDecision(action=ModelPolicyAction.DENY, rule=policy.rules[0])
            for _, decision in denied
        )

    def test_a_default_denial_carries_no_rule(self) -> None:
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)

        [(ref, decision)] = explain_denied_refs([_ref()], policy)

        assert ref == _ref()
        assert decision.rule is None
        assert not decision.is_allowed

    def test_an_empty_chain_is_never_denied(self) -> None:
        # A cleared chain has nothing to govern, even under deny-all.
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)

        assert explain_denied_refs([], policy) == []


class TestModelChainDeniedError:
    """The error renders each denied model and its deciding rule for an operator."""

    def test_names_the_ref_in_full_and_the_rule_as_written(self) -> None:
        policy = _deny("meta.*")
        error = ModelChainDeniedError(
            explain_denied_refs([_ref("meta.llama-3")], policy)
        )

        message = str(error)

        assert "bedrock_runtime/meta.llama-3 (us-east-1)" in message
        assert "denied by rule meta.*" in message
        # The rule reads as an operator would write it, not as its positional
        # selector identity.
        assert "||||" not in message

    def test_names_the_policy_default_when_no_rule_decided(self) -> None:
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
        error = ModelChainDeniedError(explain_denied_refs([_ref()], policy))

        assert "denied by policy default" in str(error)

    def test_lists_every_denied_member_and_exposes_their_ids(self) -> None:
        policy = _deny("meta.*")
        error = ModelChainDeniedError(
            explain_denied_refs([_ref("meta.llama-3"), _ref("meta.llama-4")], policy)
        )

        assert error.denied_model_ids == ["meta.llama-3", "meta.llama-4"]
        assert "meta.llama-3" in str(error)
        assert "meta.llama-4" in str(error)

    def test_is_a_value_error(self) -> None:
        # Callers that treat bad input generically still catch it.
        with pytest.raises(ValueError):
            raise ModelChainDeniedError([])

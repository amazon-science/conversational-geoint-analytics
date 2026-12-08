"""Pure model-access governance evaluation.

Resolves whether a concrete :class:`ModelRef` is allowed by an ordered
:class:`ModelGovernancePolicy`. The first rule that matches wins; when no rule
matches the policy's ``default_action`` is returned. This module is pure — it
depends only on the standard library and domain models.
"""

from fnmatch import fnmatchcase

from fangorn.entmoot.domain.models.llm import (
    ModelAccessDecision,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
)


class ModelChainDeniedError(ValueError):
    """A routing chain contains models the governance policy denies.

    Carries the denied refs with their deciding decisions so a caller can log
    the model ids or render them for an operator. ``str()`` is the
    operator-facing sentence: each denied model in chain order with the rule
    that decided it (or ``policy default``).
    """

    def __init__(self, denied: list[tuple[ModelRef, ModelAccessDecision]]) -> None:
        self.denied = denied
        super().__init__(self._describe(denied))

    @property
    def denied_model_ids(self) -> list[str]:
        """The denied models' ids, in chain order."""
        return [ref.model_id for ref, _ in self.denied]

    @staticmethod
    def _describe(denied: list[tuple[ModelRef, ModelAccessDecision]]) -> str:
        entries: list[str] = []
        for ref, decision in denied:
            reason = (
                f"rule {decision.rule.describe()}"
                if decision.rule is not None
                else "policy default"
            )
            entries.append(
                f"{ref.provider.value}/{ref.model_id} ({ref.region}) denied by {reason}"
            )
        listed = "; ".join(entries)
        return (
            "The routing chain is denied by the effective model governance policy: "
            f"{listed}. Allow these models in the governance policy, or route to "
            "models it permits."
        )


def _rule_matches(rule: ModelIdPolicyRule, ref: ModelRef) -> bool:
    """Return whether a single rule matches a model reference.

    A rule matches when its glob pattern matches the ref's model id and each
    non-``None`` filter dimension equals the corresponding ref field. A filter
    left as ``None`` is treated as a wildcard for that dimension.

    Args:
        rule: The governance rule to test.
        ref: The concrete model reference being evaluated.

    Returns:
        ``True`` if the rule applies to ``ref``, otherwise ``False``.
    """
    if not fnmatchcase(ref.model_id, rule.model_id_pattern):
        return False
    if rule.provider is not None and rule.provider != ref.provider:
        return False
    if rule.routing_scope is not None and rule.routing_scope != ref.routing_scope:
        return False
    if rule.geography is not None and rule.geography != ref.geography:
        return False
    if rule.region is not None and rule.region != ref.region:
        return False
    return True


def evaluate_model_access(
    policy: ModelGovernancePolicy, ref: ModelRef
) -> ModelPolicyAction:
    """Evaluate a model reference against a governance policy.

    Delegates to :func:`explain_model_access` and drops the deciding rule, so
    the two functions cannot disagree about a decision.

    Args:
        policy: The ordered governance policy to apply.
        ref: The concrete model reference being evaluated.

    Returns:
        The governance decision for ``ref``.
    """
    return explain_model_access(policy, ref).action


def explain_model_access(
    policy: ModelGovernancePolicy, ref: ModelRef
) -> ModelAccessDecision:
    """Evaluate a model reference and name the rule that decided it.

    Rules are evaluated in order and the first matching rule's action wins. The
    deciding rule is returned alongside the action so a caller can tell an
    operator which contract applied. When no rule matches, the policy's
    ``default_action`` decides and there is no rule to name.

    Args:
        policy: The ordered governance policy to apply.
        ref: The concrete model reference being evaluated.

    Returns:
        The governance decision and the rule that produced it (``None`` when
        the policy default decided).
    """
    for rule in policy.rules:
        if _rule_matches(rule, ref):
            return ModelAccessDecision(action=rule.action, rule=rule)
    return ModelAccessDecision(action=policy.default_action)


def filter_allowed_refs(
    refs: list[ModelRef],
    policy: ModelGovernancePolicy,
) -> list[ModelRef]:
    """Filter a candidate chain while preserving its configured order."""
    return [
        ref
        for ref in refs
        if evaluate_model_access(policy, ref) == ModelPolicyAction.ALLOW
    ]


def explain_denied_refs(
    refs: list[ModelRef],
    policy: ModelGovernancePolicy,
) -> list[tuple[ModelRef, ModelAccessDecision]]:
    """Return the chain members a policy denies, each with its deciding verdict.

    The complement of :func:`filter_allowed_refs`: that keeps what passes, this
    reports what does not and why, in chain order.

    Args:
        refs: The candidate chain, primary first.
        policy: The governance policy to judge it by.

    Returns:
        ``(ref, decision)`` for every denied member, in chain order. Empty when
        the whole chain is allowed.
    """
    denied: list[tuple[ModelRef, ModelAccessDecision]] = []
    for ref in refs:
        decision = explain_model_access(policy, ref)
        if not decision.is_allowed:
            denied.append((ref, decision))
    return denied


__all__ = [
    "ModelChainDeniedError",
    "evaluate_model_access",
    "explain_denied_refs",
    "explain_model_access",
    "filter_allowed_refs",
]

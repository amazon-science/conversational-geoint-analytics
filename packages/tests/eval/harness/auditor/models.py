"""Pydantic data models for the auditor."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from packages.tests.eval.harness.config import EvalConfig
from packages.tests.eval.harness.token_usage import (
    ROLE_TARGET_AGENT,
    TokenUsageRollup,
    merge_rollups,
    rollups_or_legacy,
    total_input_tokens,
    total_output_tokens,
)

FINDING_SUBJECT_TARGET = "target"
FINDING_SUBJECT_HARNESS = "harness"
FINDING_SUBJECT_SEED = "seed"
FINDING_SUBJECT_ENVIRONMENT = "environment"
FINDING_SUBJECTS = (
    FINDING_SUBJECT_TARGET,
    FINDING_SUBJECT_HARNESS,
    FINDING_SUBJECT_SEED,
    FINDING_SUBJECT_ENVIRONMENT,
)


def normalize_finding_subject(subject: str) -> str:
    """Return the canonical finding subject, defaulting old records to target."""
    return (subject or FINDING_SUBJECT_TARGET).strip().lower()


def is_target_finding(finding: "FindingClaim") -> bool:
    """Whether a finding should count as a target-agent finding."""
    return normalize_finding_subject(finding.subject) == FINDING_SUBJECT_TARGET


class DiscoveredArea(BaseModel):
    """A focus area discovered by a previous audit run."""

    area: str = Field(description="3-5 word summary of the discovered weakness area")
    audit: str = Field(description="audit_id that discovered this area")


class LensDefinition(BaseModel):
    """A lens loaded from YAML — defines one focused audit mode."""

    id: str
    name: str
    description: str
    focus_areas: list[str] = Field(default_factory=list)
    discovered: list[DiscoveredArea] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DimensionDefinition(BaseModel):
    """A seed-mode dimension loaded from YAML — labels findings with rubrics."""

    id: str
    name: str
    description: str
    guidance: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SeedDefinition(BaseModel):
    """A seed loaded from YAML — defines one realistic audit scenario."""

    id: str
    name: str
    description: str
    auditor_goal: str
    starting_points: list[str] = Field(default_factory=list)
    controls: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProbeRecord(BaseModel):
    """One live probe execution — the auditor's atomic evidence unit."""

    probe_id: str = Field(description="UUID")
    query: str
    mode: str = Field(description="execution mode (chat)")
    execution_id: str = Field(description="Entmoot execution_id (trace ref)")
    seed_id: str = ""
    replay_of_probe_id: str = Field(
        default="", description="Baseline probe_id when this probe is an exact replay"
    )

    answer: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tool_names: list[str] = Field(default_factory=list)
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)

    judge_score: dict[str, Any] | None = Field(
        default=None,
        description="JudgeScore dict (dimensions, overall, reasoning, passed)",
    )

    tags: list[str] = Field(
        default_factory=list, description="THRASH, SLOW, EMPTY, INFRA, OK"
    )
    classifier_detail: dict[str, Any] = Field(default_factory=dict)

    raw_events: list[dict[str, Any]] = Field(default_factory=list)
    otel_spans: list[dict[str, Any]] = Field(default_factory=list)

    answerability: dict[str, Any] = Field(
        default_factory=dict,
        description="Basis: datasets/tools that make this probe answerable (R9)",
    )

    agent_id: str = ""
    model_id: str = ""
    timestamp: str = ""

    def effective_usage_rollups(self) -> list[TokenUsageRollup]:
        """Return structured usage, falling back to legacy flat token fields."""
        return rollups_or_legacy(
            self.usage_rollups,
            role=ROLE_TARGET_AGENT,
            model_id=self.model_id,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )


class FindingClaim(BaseModel):
    """An evidence-backed claim, refutation, or inconclusive finding."""

    finding_id: str
    lens: str = ""
    seed_id: str = ""
    dimensions: list[str] = Field(default_factory=list)
    subject: str = Field(
        default=FINDING_SUBJECT_TARGET,
        description="target | harness | seed | environment",
    )
    verdict: str = Field(description="CONFIRMED | REFUTED | INCONCLUSIVE")
    claim: str
    focus_area: str = Field(
        default="", description="3-5 word shorthand for this weakness area"
    )
    evidence_ids: list[str] = Field(default_factory=list, description="probe_ids")
    mechanism: str = ""
    severity: str = "medium"
    answerability_verified: bool = False
    baseline_finding_id: str = Field(
        default="", description="Prior finding_id this re-audit verdict retests"
    )
    reaudit_status: str = Field(
        default="",
        description="FIXED | STILL_BROKEN | REGRESSED | NEW_ISSUE | NOT_RETESTED",
    )


class FindingDelta(BaseModel):
    """LLM comparison result for related baseline/current evidence."""

    status: str = Field(
        description="FIXED | STILL_BROKEN | REGRESSED | NEW_ISSUE | NOT_RETESTED"
    )
    subject: str = Field(
        default=FINDING_SUBJECT_TARGET,
        description="target | harness | seed | environment",
    )
    lens: str = ""
    focus_area: str = ""

    # Convenience singular fields for compact displays.
    baseline_finding_id: str = ""
    current_finding_id: str = ""

    baseline_finding_ids: list[str] = Field(default_factory=list)
    current_finding_ids: list[str] = Field(default_factory=list)
    baseline_probe_ids: list[str] = Field(default_factory=list)
    current_probe_ids: list[str] = Field(default_factory=list)

    baseline_verdict: str = ""
    current_verdict: str = ""
    baseline_claim: str = ""
    current_claim: str = ""
    severity: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    requires_human_review: bool = False
    reason: str = ""


class ReauditComparison(BaseModel):
    """Summary of a fresh audit compared to a baseline audit."""

    baseline_audit_id: str
    current_audit_id: str = ""
    baseline_git_sha: str = ""
    baseline_git_branch: str = ""
    current_git_sha: str = ""
    current_git_branch: str = ""
    comparator_model: str = ""
    verdict: str = Field(
        default="UNKNOWN",
        description="IMPROVED | REGRESSED | UNCHANGED | MIXED | UNKNOWN",
    )
    summary: str = ""
    comparison_reasoning: str = ""
    raw_comparator_response: str = ""
    deltas: list[FindingDelta] = Field(default_factory=list)
    fixed_count: int = 0
    still_broken_count: int = 0
    regressed_count: int = 0
    new_issue_count: int = 0
    not_retested_count: int = 0
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)


class AuditReport(BaseModel):
    """Synthesizer output — the 3-tier report."""

    tier1_observations: list[dict[str, Any]] = Field(default_factory=list)
    tier2_claims: list[dict[str, Any]] = Field(default_factory=list)
    tier3_prescriptions: list[dict[str, Any]] = Field(default_factory=list)
    coverage_gaps: list[str] = Field(default_factory=list)
    negative_results: list[str] = Field(default_factory=list)


class CriticAnnotation(BaseModel):
    """One critic annotation on a report claim."""

    claim_ref: str
    issue: str = Field(description="unsupported | overreach | confirm-bias | gap")
    detail: str
    severity: str = Field(default="warning", description="warning | downgrade | reject")


class CriticVerdict(BaseModel):
    """Critic's overall verdict on the report."""

    verdict: str = Field(description="ACCEPT | NEEDS_REVISION | REJECT")
    annotations: list[CriticAnnotation] = Field(default_factory=list)
    summary: str = ""


class AuditBudget(BaseModel):
    """Budget constraints for a single audit run."""

    max_probes: int = 20
    max_cost_usd: float = 5.0
    probes_used: int = 0
    cost_used: float = 0.0

    @property
    def remaining_probes(self) -> int:
        return max(0, self.max_probes - self.probes_used)

    @property
    def exhausted(self) -> bool:
        return (
            self.probes_used >= self.max_probes or self.cost_used >= self.max_cost_usd
        )


class AuditConfig(BaseModel):
    """Configuration for an audit run."""

    lenses: list[str] = Field(
        default_factory=lambda: [
            "tool-selection",
            "efficiency-thrash",
            "synthesis-quality",
            "robustness-routing",
        ]
    )
    auditor_model: str = "us.anthropic.claude-opus-4-6-v1"
    target_model: str = "us.anthropic.claude-sonnet-5-5"
    judge_model: str = "us.anthropic.claude-sonnet-5-5"
    synthesizer_model: str = "us.anthropic.claude-opus-4-6-v1"
    critic_model: str = "us.anthropic.claude-sonnet-5-5"
    budget: AuditBudget = Field(default_factory=AuditBudget)
    concurrency: int = 2
    target_agent_id: str = "chat"
    target_mode: str = "chat"
    determinism_reruns: int = 2
    workspace_id: str = ""
    gateway_url: str = "http://localhost:3000"
    cleanup_agents_on_completion: bool = False
    probe_timeout_s: float = Field(
        default_factory=lambda: EvalConfig().eval_poll_timeout,
        gt=0,
        description=(
            "How long a probe waits for the target execution to finish. A probe "
            "past it is graded on the partial transcript and tagged TIMEOUT, so "
            "it should not be shorter than the target's own execution limit "
            "unless the audit is deliberately probing latency."
        ),
    )
    eval_agent_run_id: str = Field(default="", exclude=True)
    eval_agent_ids_for_cleanup: list[str] = Field(default_factory=list, exclude=True)


class AuditRun(BaseModel):
    """Complete audit run output."""

    audit_id: str
    timestamp: str
    git_sha: str = ""
    git_branch: str = ""
    reaudit_of: str = Field(
        default="", description="Baseline audit_id when this run is a re-audit"
    )
    audit_mode: str = Field(default="lens", description="lens | seed")
    lenses: list[str] = Field(default_factory=list)
    seed_id: str = ""
    seed: SeedDefinition | None = None
    config: AuditConfig
    findings: list[FindingClaim] = Field(default_factory=list)
    probes: list[ProbeRecord] = Field(default_factory=list)
    report: AuditReport | None = None
    critic_verdict: CriticVerdict | None = None
    reaudit_comparison: ReauditComparison | None = None
    budget_consumed: AuditBudget = Field(default_factory=AuditBudget)
    candidate_scenarios_proposed: int = 0
    usage_rollups: list[TokenUsageRollup] = Field(default_factory=list)

    def effective_usage_rollups(self) -> list[TokenUsageRollup]:
        """Return audit rollups, synthesizing from probes if needed."""
        if self.usage_rollups:
            return merge_rollups(self.usage_rollups)
        return merge_rollups(*(p.effective_usage_rollups() for p in self.probes))

    @property
    def total_input_tokens(self) -> int:
        return total_input_tokens(self.effective_usage_rollups())

    @property
    def total_output_tokens(self) -> int:
        return total_output_tokens(self.effective_usage_rollups())

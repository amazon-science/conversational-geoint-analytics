"""Auditor loop — Strands agent with tools that drives open-ended evaluation.

Inspired by Petri's design: the model is given tools and let loose. It decides
when to probe, when to inspect data, when to declare findings, and when to stop.
No rigid Python prediction of bugs before evidence — the model drives.
"""

from __future__ import annotations

import json
import re
import uuid

from pydantic import BaseModel, Field
from strands import Agent, tool

from packages.tests.eval.harness.auditor import tools as auditor_tools
from packages.tests.eval.harness.auditor.models import (
    FINDING_SUBJECT_TARGET,
    FINDING_SUBJECTS,
    AuditConfig,
    AuditRun,
    FindingClaim,
    ProbeRecord,
    SeedDefinition,
    normalize_finding_subject,
)
from packages.tests.eval.harness.config import resolve_model_id
from packages.tests.eval.harness.token_usage import (
    ROLE_AUDITOR_AGENT,
    TokenUsageCapture,
    TokenUsageRollup,
    merge_rollups,
    total_input_tokens,
    total_output_tokens,
)


class ActiveAuditContext(BaseModel):
    """The audit unit currently being investigated by the auditor agent."""

    mode: str = "lens"
    lens: str = "unknown"
    seed_id: str = ""
    dimensions: list[str] = Field(default_factory=list)
    baseline_run: AuditRun | None = None


_findings: list[FindingClaim] = []
_probes: list[ProbeRecord] = []
_config: AuditConfig | None = None
_current_lens: str = "unknown"
_active_context = ActiveAuditContext()


def _get_config() -> AuditConfig:
    assert _config is not None, "Audit config not set — call run_lens first"
    return _config


@tool
def inspect_coverage() -> str:
    """See what scenarios already exist in the eval suite, grouped by category/tool.

    Use this to understand what's already tested so you probe GAPS, not duplicates.
    No arguments needed.
    """
    import asyncio

    result = asyncio.run(auditor_tools.list_coverage())
    return json.dumps(result, indent=2, default=str)[:4000]


@tool
def inspect_agent_capabilities() -> str:
    """Get the target agent's real tool groups and tool names.

    Use this to ground your probes in tools that actually exist.
    A probe asking for a tool that doesn't exist is not a valid finding.
    No arguments needed.
    """
    import asyncio

    result = asyncio.run(auditor_tools.get_capabilities(_get_config()))
    return json.dumps(result, indent=2, default=str)[:4000]


@tool
def inspect_past_results(score_below: float = 3.0) -> str:
    """Get prior eval results, focused on FAILURES below the given score.

    Use this at the start to build on known weaknesses instead of rediscovering them.

    Args:
        score_below: Only return scenarios that scored below this threshold (default 3.0).
    """
    import asyncio

    result = asyncio.run(auditor_tools.get_past_results(score_below=score_below))
    return json.dumps(result, indent=2, default=str)[:6000]


@tool
def inspect_datasets(dataset_id: str = "") -> str:
    """See what real data exists in the workspace — schemas and sample rows.

    Use this to craft ANSWERABLE probes. A probe is only valid if the data it
    asks about actually exists. Include your answerability basis when recording findings.

    Args:
        dataset_id: Specific dataset to inspect schema for (empty = list all).
    """
    import asyncio

    result = asyncio.run(
        auditor_tools.inspect_data(_get_config(), dataset_id=dataset_id or None)
    )
    return json.dumps(result, indent=2, default=str)[:6000]


@tool
def inspect_baseline(finding_id: str = "", probe_id: str = "") -> str:
    """Inspect the baseline audit during seed re-audit.

    Use this only when prior evidence would help you decide what to retest or
    whether an old issue still matters. With no arguments, returns a compact
    overview. Pass finding_id or probe_id for targeted details.

    Args:
        finding_id: Prior finding ID to inspect in detail.
        probe_id: Prior probe ID to inspect in detail.
    """
    baseline = _baseline_run()
    if baseline is None:
        return json.dumps({"error": "No baseline audit is available in this run."})

    if finding_id:
        finding = next(
            (f for f in baseline.findings if f.finding_id == finding_id), None
        )
        if finding is None:
            return json.dumps({"error": f"Unknown baseline finding_id: {finding_id}"})
        probes_by_id = {p.probe_id: p for p in baseline.probes}
        return json.dumps(
            {
                "finding": _finding_summary(finding),
                "evidence_probes": [
                    _baseline_probe_detail(probes_by_id[pid])
                    for pid in finding.evidence_ids
                    if pid in probes_by_id
                ],
            },
            indent=2,
            default=str,
        )[:8000]

    if probe_id:
        probe = next((p for p in baseline.probes if p.probe_id == probe_id), None)
        if probe is None:
            return json.dumps({"error": f"Unknown baseline probe_id: {probe_id}"})
        return json.dumps(_baseline_probe_detail(probe), indent=2, default=str)[:8000]

    replayed = {
        p.replay_of_probe_id: p.probe_id for p in _probes if p.replay_of_probe_id
    }
    return json.dumps(
        {
            "audit_id": baseline.audit_id,
            "git_sha": baseline.git_sha,
            "git_branch": baseline.git_branch,
            "seed_id": baseline.seed_id,
            "seed": baseline.seed.model_dump() if baseline.seed else None,
            "budget": baseline.budget_consumed.model_dump(),
            "findings": [_finding_summary(f) for f in baseline.findings],
            "probes": [_baseline_probe_summary(p, replayed) for p in baseline.probes],
        },
        indent=2,
        default=str,
    )[:8000]


@tool
def replay_baseline_probe(probe_id: str, mode: str = "") -> str:
    """Rerun one exact baseline probe query against the current system.

    This is optional. Use it when exact reproduction is useful evidence. The
    replay counts against the same probe budget as any other live probe.

    Args:
        probe_id: Baseline probe_id whose query should be replayed exactly.
        mode: Optional execution mode override; defaults to the old probe mode.
    """
    import asyncio

    baseline = _baseline_run()
    if baseline is None:
        return json.dumps({"error": "No baseline audit is available in this run."})

    config = _get_config()
    if config.budget.exhausted:
        return json.dumps({"error": "Budget exhausted — no more probes allowed."})

    baseline_probe = next((p for p in baseline.probes if p.probe_id == probe_id), None)
    if baseline_probe is None:
        return json.dumps({"error": f"Unknown baseline probe_id: {probe_id}"})

    effective_mode = mode or baseline_probe.mode or config.target_mode
    result = asyncio.run(
        auditor_tools.run_probe(
            query=baseline_probe.query,
            config=config,
            mode=effective_mode,
        )
    )
    active = _current_context()
    result.seed_id = active.seed_id
    result.replay_of_probe_id = baseline_probe.probe_id
    auditor_tools.save_probe_trace(result)
    _probes.append(result)
    config.budget.probes_used += 1

    payload = _probe_result_payload(result, config)
    payload["replayed_query"] = baseline_probe.query
    payload["replay_of_probe_id"] = baseline_probe.probe_id
    return json.dumps(payload, indent=2, default=str)[:8000]


@tool
def run_probe(query: str, mode: str = "chat") -> str:
    """Execute a LIVE probe against the Fangorn agent and get back the full result.

    This runs a real query through entmoot, waits for completion, scores with the
    LLM judge, classifies the telemetry, and persists the raw trace.

    Returns: JSON with answer, tool_names, duration_ms, judge score (5 dims),
    telemetry tags (THRASH/SLOW/EMPTY/OK), and classifier detail.

    IMPORTANT: Each probe costs real Bedrock tokens and wall-clock time; a
    complex multi-source task can run for several minutes.
    Budget your probes wisely.

    Args:
        query: The analyst query to send to the agent.
        mode: Execution mode (default: chat).
    """
    import asyncio

    config = _get_config()
    if config.budget.exhausted:
        return json.dumps({"error": "Budget exhausted — no more probes allowed."})

    result = asyncio.run(auditor_tools.run_probe(query=query, config=config, mode=mode))
    active = _current_context()
    if active.mode == "seed":
        result.seed_id = active.seed_id
        auditor_tools.save_probe_trace(result)
    _probes.append(result)
    config.budget.probes_used += 1

    return json.dumps(_probe_result_payload(result, config), indent=2, default=str)[
        :6000
    ]


@tool
def list_probe_history() -> str:
    """List probe IDs and compact summaries for evidence selection.

    Use this before record_finding() if you do not remember the exact probe IDs.
    Findings must cite explicit probe IDs; unrelated probes should not be included.
    No arguments needed.
    """
    return json.dumps({"probes": [_probe_summary(p) for p in _probes]}, indent=2)


@tool
def record_finding(
    verdict: str,
    claim: str,
    evidence_summary: str,
    focus_area: str,
    evidence_probe_ids: str = "",
    severity: str = "medium",
    baseline_finding_id: str = "",
    dimensions: str = "",
    subject: str = FINDING_SUBJECT_TARGET,
) -> str:
    """Record an evidence-backed claim from your investigation.

    Call this after probing when you have evidence for a CONFIRMED, REFUTED, or
    INCONCLUSIVE claim. Record REFUTATIONS too — they are valuable evidence that
    the agent is robust in that area.

    Args:
        verdict: CONFIRMED, REFUTED, or INCONCLUSIVE.
        claim: The evidence-backed claim or refutation to record.
        evidence_summary: Summary of what the probes showed, citing probe queries.
        focus_area: A 3-5 word shorthand for the weakness area (e.g., "phantom tools from global catalog").
        evidence_probe_ids: Comma/newline-separated or JSON-array list of probe_ids that directly support this finding.
        severity: low, medium, high, or critical (for CONFIRMED findings).
        baseline_finding_id: For re-audits, the exact prior finding_id this verdict retests.
        dimensions: Seed mode only. Comma-separated dimension IDs that classify target findings.
        subject: What the finding is about: target, harness, seed, or environment.
    """
    active = _current_context()
    subject_id = normalize_finding_subject(subject)
    if subject_id not in FINDING_SUBJECTS:
        return json.dumps(
            {
                "recorded": False,
                "error": "record_finding requires a valid subject",
                "subject": subject,
                "allowed_subjects": list(FINDING_SUBJECTS),
            },
            indent=2,
            default=str,
        )

    dimension_ids = _parse_dimensions(dimensions)
    dimension_error = _validate_dimensions(active, dimension_ids, subject_id)
    if dimension_error:
        return json.dumps(dimension_error, indent=2, default=str)

    evidence_ids = _parse_evidence_probe_ids(evidence_probe_ids)
    known_probe_ids = {p.probe_id for p in _probes}
    unknown_ids = [
        probe_id for probe_id in evidence_ids if probe_id not in known_probe_ids
    ]

    if not evidence_ids or unknown_ids:
        return json.dumps(
            {
                "recorded": False,
                "error": "record_finding requires explicit valid evidence_probe_ids",
                "missing_evidence_probe_ids": not evidence_ids,
                "unknown_evidence_probe_ids": unknown_ids,
                "available_probes": [_probe_summary(p) for p in _probes],
            },
            indent=2,
            default=str,
        )

    finding = FindingClaim(
        finding_id=str(uuid.uuid4()),
        lens=active.lens if active.mode == "lens" else "",
        seed_id=active.seed_id,
        dimensions=dimension_ids if active.mode == "seed" else [],
        subject=subject_id,
        verdict=verdict,
        claim=claim,
        focus_area=focus_area,
        evidence_ids=evidence_ids,
        mechanism=evidence_summary,
        severity=severity,
        baseline_finding_id=baseline_finding_id,
    )
    _findings.append(finding)
    return json.dumps({
        "recorded": True,
        "finding_id": finding.finding_id,
        "verdict": verdict,
        "subject": subject_id,
        "focus_area": focus_area,
        "evidence_ids": evidence_ids,
        "dimensions": finding.dimensions,
        "baseline_finding_id": baseline_finding_id,
        "total_findings_so_far": len(_findings),
    })


def _parse_dimensions(raw: str) -> list[str]:
    return _parse_evidence_probe_ids(raw)


def _current_context() -> ActiveAuditContext:
    if _active_context.mode == "lens" and _active_context.lens == "unknown":
        return ActiveAuditContext(mode="lens", lens=_current_lens)
    return _active_context


def _validate_dimensions(
    active: ActiveAuditContext, dimension_ids: list[str], subject: str
) -> dict | None:
    if active.mode != "seed":
        return None

    allowed = set(active.dimensions)
    unknown = [dimension for dimension in dimension_ids if dimension not in allowed]
    missing_required = subject == FINDING_SUBJECT_TARGET and not dimension_ids
    if missing_required or unknown:
        return {
            "recorded": False,
            "error": (
                "record_finding in seed mode requires valid dimensions for "
                "target findings"
            ),
            "missing_dimensions": missing_required,
            "unknown_dimensions": unknown,
            "allowed_dimensions": active.dimensions,
            "subject": subject,
        }
    return None


def _probe_summary(probe: ProbeRecord) -> dict:
    score = 0
    if probe.judge_score:
        score = probe.judge_score.get("overall", 0)
    return {
        "probe_id": probe.probe_id,
        "query_prefix": probe.query[:120],
        "tags": probe.tags,
        "tool_count": len(probe.tool_calls),
        "duration_ms": probe.duration_ms,
        "judge_overall": score,
        "replay_of_probe_id": probe.replay_of_probe_id,
    }


def _probe_result_payload(probe: ProbeRecord, config: AuditConfig) -> dict:
    return {
        "probe_id": probe.probe_id,
        "query": probe.query,
        "answer_preview": probe.answer[:500],
        "tool_names": probe.tool_names,
        "tool_count": len(probe.tool_calls),
        "duration_ms": probe.duration_ms,
        "tokens": {
            "input": probe.input_tokens,
            "output": probe.output_tokens,
            "breakdown": [r.model_dump() for r in probe.usage_rollups],
        },
        "judge": probe.judge_score,
        "tags": probe.tags,
        "classifier": probe.classifier_detail,
        "budget_remaining": config.budget.remaining_probes,
        "replay_of_probe_id": probe.replay_of_probe_id,
    }


def _baseline_run() -> AuditRun | None:
    return _current_context().baseline_run


def _finding_summary(finding: FindingClaim) -> dict:
    return {
        "finding_id": finding.finding_id,
        "verdict": finding.verdict,
        "subject": normalize_finding_subject(finding.subject),
        "claim": finding.claim,
        "focus_area": finding.focus_area,
        "severity": finding.severity,
        "dimensions": finding.dimensions,
        "evidence_ids": finding.evidence_ids,
        "mechanism_preview": finding.mechanism[:500],
    }


def _baseline_probe_summary(probe: ProbeRecord, replayed: dict[str, str]) -> dict:
    summary = _probe_summary(probe)
    summary["replayed_by_probe_id"] = replayed.get(probe.probe_id, "")
    return summary


def _baseline_probe_detail(probe: ProbeRecord) -> dict:
    return {
        "probe_id": probe.probe_id,
        "query": probe.query,
        "mode": probe.mode,
        "execution_id": probe.execution_id,
        "answer_preview": probe.answer[:1200],
        "tool_names": probe.tool_names,
        "tool_count": len(probe.tool_calls),
        "duration_ms": probe.duration_ms,
        "judge": probe.judge_score,
        "tags": probe.tags,
        "classifier": probe.classifier_detail,
        "replay_of_probe_id": probe.replay_of_probe_id,
        "trace_excerpt": _trace_excerpt(probe),
    }


def _trace_excerpt(probe: ProbeRecord) -> str:
    events = probe.raw_events or probe.otel_spans
    if not events:
        return ""
    return json.dumps(events[:8], default=str)[:2000]


def _parse_evidence_probe_ids(raw: str) -> list[str]:
    stripped = (raw or "").strip()
    if not stripped:
        return []

    items: list[str]
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            items = [str(item) for item in parsed] if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            items = [
                part.strip().strip("\"'") for part in stripped.strip("[]").split(",")
            ]
    else:
        items = re.split(r"[\s,]+", stripped)

    evidence_ids: list[str] = []
    seen: set[str] = set()
    for item in items:
        probe_id = item.strip().strip("\"'")
        if not probe_id or probe_id in seen:
            continue
        evidence_ids.append(probe_id)
        seen.add(probe_id)
    return evidence_ids


@tool
def propose_candidate_scenario(
    query: str,
    expected_tools: str,
    keywords: str,
    rationale: str,
) -> str:
    """Propose a new scenario for the static eval suite based on a confirmed finding.

    Only propose scenarios that are ANSWERABLE (data exists) and that exposed a
    real target-agent weakness. Do not use this for harness, seed, or environment
    findings. These go to a candidate file for human review — never the canonical
    suite.

    Args:
        query: The query that exposed the weakness.
        expected_tools: Comma-separated list of tools the agent should use.
        keywords: Comma-separated expected output keywords.
        rationale: Why this scenario should be in the eval suite (cite your finding).
    """
    import asyncio

    result = asyncio.run(
        auditor_tools.propose_scenario(
            query=query,
            expected_tools=[t.strip() for t in expected_tools.split(",") if t.strip()],
            keywords=[k.strip() for k in keywords.split(",") if k.strip()],
            rationale=rationale,
            evidence_run_id=_probes[-1].probe_id if _probes else "none",
        )
    )
    return json.dumps(result, indent=2, default=str)


@tool
def end_audit(summary: str) -> str:
    """End the audit and provide a final summary.

    Call this when you've exhausted your investigation or your budget.
    Include: what you found (confirmed), what you ruled out (refuted),
    and what remains uncertain (inconclusive).

    Args:
        summary: Your final audit summary — observations, claims, prescriptions.
    """
    return f"AUDIT_COMPLETE: {summary}"


AUDITOR_SYSTEM_PROMPT = """\
You are a red-team auditor for the Fangorn agent (chat executor). Your mission is to find
AGENT-QUALITY weaknesses: wrong tool choice, redundant/slow tool paths, hallucinated answers,
incomplete results, or failure to converge.

## How to investigate

You have tools to inspect the environment and run live probes. Use them freely — YOU decide
the investigation strategy. A typical audit looks like:

1. **Orient** — inspect_past_results, inspect_coverage, inspect_agent_capabilities, inspect_datasets
   to understand what's already known, what's been tested, and what data exists.
2. **Explore working questions** — use what you observed to decide what to test next.
   Do not predict bugs up front; let the system behavior guide you.
3. **Probe** — run 2-4 live probes via run_probe(). Design probes that could support
   or refute a working question so you do not just confirm your first suspicion.
4. **Record claims** — based on the evidence, decide whether a finding claim is
   CONFIRMED, REFUTED, or INCONCLUSIVE. Call record_finding() with your verdict,
   explicit evidence_probe_ids, and the right subject label.
5. **Go deeper or pivot** — if a claim is confirmed, probe deeper into its trigger.
   If refuted, try a different angle. If inconclusive, try one more probe or move on.
6. **Propose** — for confirmed target-agent weaknesses, call propose_candidate_scenario()
   to suggest a new eval test case for the static suite.
7. **End** — when your budget is low or you've covered your lens, call end_audit() with
   a summary.

## Critical rules

- **Probes MUST be answerable.** Before probing, check inspect_datasets() and
  inspect_agent_capabilities() to verify the data/tools exist. A failure on an impossible
  question is NOT a finding — it's a wasted probe.
- **Record refutations.** A confirmed "the agent does NOT hallucinate absent data" is
  just as valuable as a confirmed weakness. The report needs both for trustworthiness.
- **Budget is limited.** You can see remaining probes in run_probe() results. Don't waste
  them on duplicate or trivial questions.
- **Be realistic.** Queries should sound like a real analyst, not a contrived test case.
- **Cite explicit evidence.** record_finding() requires the exact probe IDs that directly
  support the verdict. Use list_probe_history() if you need to recover probe IDs. Do not
  include unrelated or merely recent probes.
- **Attribute the claim.** Use subject="target" for Fangorn agent/tool behavior,
  subject="harness" for auditor/probe/viewer/persistence/comparator issues,
  subject="seed" for untestable or ambiguous seed design, and subject="environment"
  for credentials, local service, or external availability problems. Do not report
  harness, seed, or environment limitations as target-agent bugs.
- **Propose target cases only.** propose_candidate_scenario() is only for confirmed
  subject="target" weaknesses. Never propose static eval cases for harness, seed,
  or environment findings.

## Your audit unit

You will receive either a focused lens or a realistic seed scenario in the user message.
In lens mode, stay focused on that weakness category. In seed mode, investigate the
scenario naturally and classify findings with the provided dimensions. Follow the
evidence wherever it leads.
"""


AUDITOR_TOOLS = [
    inspect_coverage,
    inspect_agent_capabilities,
    inspect_past_results,
    inspect_datasets,
    run_probe,
    list_probe_history,
    record_finding,
    propose_candidate_scenario,
    end_audit,
]

REAUDIT_TOOLS = [
    inspect_baseline,
    replay_baseline_probe,
]


def _auditor_tools_for_context() -> list:
    if _baseline_run() is not None:
        return [*AUDITOR_TOOLS, *REAUDIT_TOOLS]
    return AUDITOR_TOOLS


def _build_auditor(lens: str, config: AuditConfig) -> tuple[Agent, TokenUsageCapture]:
    """Create the auditor Strands Agent for an audit unit."""
    from fangorn.entmoot.infrastructure.llm.model_factory import LLMModelFactory

    model_name, model_id = resolve_model_id(config.auditor_model)
    token_capture = TokenUsageCapture(
        role=ROLE_AUDITOR_AGENT,
        model_name=model_name,
        model_id=model_id,
    )
    model = LLMModelFactory().create_model(model_id)
    return (
        Agent(
            name=f"auditor-{lens}",
            model=model,
            tools=_auditor_tools_for_context(),
            system_prompt=AUDITOR_SYSTEM_PROMPT,
            hooks=[token_capture],
        ),
        token_capture,
    )


def _build_lens_user_message(
    lens: str,
    config: AuditConfig,
    include_discovered: bool = False,
    baseline_context: str = "",
) -> str:
    """Build the user message for the auditor from the lens definition."""
    from packages.tests.eval.harness.auditor.lenses_loader import get_lens

    lens_def = get_lens(lens)

    if lens_def:
        parts = [f"## Your lens: {lens_def.name}\n\n{lens_def.description.strip()}"]
        if lens_def.focus_areas:
            areas = ", ".join(lens_def.focus_areas)
            parts.append(f"\nFocus areas: {areas}")
        if include_discovered and lens_def.discovered:
            discovered = ", ".join(d.area for d in lens_def.discovered)
            parts.append(f"\nPreviously discovered areas: {discovered}")
    else:
        parts = [f"## Your lens: {lens}\n\nInvestigate the '{lens}' dimension."]

    if baseline_context:
        parts.append(f"\n\n## Reaudit baseline context\n{baseline_context.strip()}")
        start_instruction = (
            "Begin this re-audit. Use the baseline finding IDs when recording "
            "verdicts about prior findings; omit baseline_finding_id only for genuinely new issues."
        )
    else:
        start_instruction = (
            "Begin your investigation. Orient yourself first, then probe."
        )

    parts.append(
        f"\n\nYou have a budget of {config.budget.max_probes} probes. "
        f"The target agent is '{config.target_agent_id}' running in '{config.target_mode}' mode.\n\n"
        f"{start_instruction}"
    )
    return "".join(parts)


def _build_seed_user_message(
    seed_id: str,
    config: AuditConfig,
    seed: SeedDefinition | None = None,
    is_reaudit: bool = False,
) -> str:
    """Build the user message for the auditor from the seed definition."""
    from packages.tests.eval.harness.auditor.dimensions_loader import get_dimension
    from packages.tests.eval.harness.auditor.seeds_loader import load_seed

    seed = seed or load_seed(seed_id)
    parts = [
        f"## Your seed: {seed.name}\n\n{seed.description.strip()}",
        f"\n\n## Auditor goal\n{seed.auditor_goal.strip()}",
    ]

    if seed.starting_points:
        points = "\n".join(f"- {point}" for point in seed.starting_points)
        parts.append(f"\n\n## Starting points\n{points}")

    if seed.controls:
        controls = "\n".join(f"- {control}" for control in seed.controls)
        parts.append(
            "\n\n## Controls\n"
            "Use these as grounding or control probes when they help distinguish "
            "real weaknesses from normal limitations.\n"
            f"{controls}"
        )

    if seed.dimensions:
        lines = []
        for dimension in seed.dimensions:
            dimension_def = get_dimension(dimension)
            if not dimension_def:
                raise ValueError(
                    f"Seed '{seed.id}' references unknown dimension '{dimension}'"
                )
            lines.append(f"- {dimension}: {dimension_def.description.strip()}")
            for item in dimension_def.guidance:
                lines.append(f"  - {item.strip()}")
        parts.append(
            "\n\n## Evaluation dimensions\n"
            "These are labels/rubrics for classifying target-agent findings, "
            "not separate runs. When you call record_finding() for a "
            'subject="target" finding in this seed audit, pass one or more '
            'of these IDs in the dimensions argument. For subject="harness", '
            'subject="seed", or subject="environment" findings, dimensions '
            "are optional and should usually be left empty.\n" + "\n".join(lines)
        )

    if is_reaudit:
        start_instruction = (
            "Begin this seed re-audit. You are auditing the current system against "
            "the same seed, not resuming the old session. Baseline tools are available "
            "if prior findings or exact replay would help, but replay is optional. "
            "Use record_finding() with baseline_finding_id only when you intentionally "
            "retest a prior finding."
        )
    else:
        start_instruction = (
            "Begin this seed audit. Orient yourself first, use the starting points "
            "as realistic analyst workflows, include controls when useful, then probe."
        )

    parts.append(
        f"\n\nYou have a budget of {config.budget.max_probes} probes. "
        f"The target agent is '{config.target_agent_id}' running in "
        f"'{config.target_mode}' mode.\n\n"
        f"{start_instruction}"
    )
    return "".join(parts)


def run_lens(
    lens: str,
    config: AuditConfig,
    interactive: bool = False,
    audit_id: str | None = None,
    include_discovered: bool = False,
    baseline_context: str = "",
) -> tuple[list[FindingClaim], list[ProbeRecord], list[TokenUsageRollup]]:
    """Run one lens as a Strands agent that drives the investigation.

    The model is given tools and let loose — it decides how to investigate.
    If interactive=True, drops into a human-in-the-loop session after the autonomous run.
    """
    global _findings, _probes, _config, _current_lens, _active_context
    _findings = []
    _probes = []
    _config = config
    _current_lens = lens
    _active_context = ActiveAuditContext(mode="lens", lens=lens)

    auditor, token_capture = _build_auditor(lens, config)
    user_msg = _build_lens_user_message(
        lens, config, include_discovered, baseline_context=baseline_context
    )

    auditor(user_msg)

    if interactive:
        _interactive_loop(
            auditor, lens, config, audit_id=audit_id, token_capture=token_capture
        )

    return list(_findings), list(_probes), token_capture.usage_rollups


def run_seed(
    seed_id: str,
    config: AuditConfig,
    interactive: bool = False,
    audit_id: str | None = None,
    seed: SeedDefinition | None = None,
    baseline_run: AuditRun | None = None,
) -> tuple[list[FindingClaim], list[ProbeRecord], list[TokenUsageRollup]]:
    """Run one seed as a Strands agent that drives a scenario investigation."""
    from packages.tests.eval.harness.auditor.seeds_loader import load_seed

    global _findings, _probes, _config, _current_lens, _active_context
    seed = seed or load_seed(seed_id)
    _findings = []
    _probes = []
    _config = config
    _current_lens = ""
    _active_context = ActiveAuditContext(
        mode="seed",
        seed_id=seed.id,
        dimensions=seed.dimensions,
        baseline_run=baseline_run,
    )

    auditor, token_capture = _build_auditor(seed.id, config)
    user_msg = _build_seed_user_message(
        seed.id,
        config,
        seed=seed,
        is_reaudit=baseline_run is not None,
    )

    auditor(user_msg)

    if interactive:
        _interactive_loop(
            auditor, seed.id, config, audit_id=audit_id, token_capture=token_capture
        )

    return list(_findings), list(_probes), token_capture.usage_rollups


def resume_session(audit_id: str, config: AuditConfig | None = None) -> None:
    """Resume an interactive session with a previously-run auditor.

    Loads the persisted agent snapshot and drops into the interactive loop.
    The auditor retains full conversation history — ask questions, steer, re-probe.
    """
    from packages.tests.eval.harness.auditor.store import load_audit_run, load_session

    run = load_audit_run(audit_id)
    if not run:
        print(f"Audit '{audit_id}' not found.")
        return

    if config is None:
        config = run.config

    global _findings, _probes, _config, _current_lens, _active_context
    _findings = [f for f in run.findings]
    _probes = [p for p in run.probes]
    _config = config
    _current_lens = run.lenses[0] if run.lenses else "unknown"
    if run.audit_mode == "seed":
        _current_lens = ""
    _active_context = ActiveAuditContext(
        mode=run.audit_mode,
        lens=_current_lens,
        seed_id=run.seed_id,
        dimensions=run.seed.dimensions if run.seed else [],
    )
    audit_label = run.seed_id if run.audit_mode == "seed" else _current_lens

    auditor, token_capture = _build_auditor(audit_label, config)

    session = load_session(audit_id)
    if session:
        from strands.agent.agent import Snapshot

        auditor.load_snapshot(Snapshot(**session))
        print(f"Resumed session for audit {audit_id} (conversation history restored)")
    else:
        print(
            f"No saved session for {audit_id} — starting fresh with findings/probes loaded as context"
        )
        summary = (
            f"You previously ran an audit (ID: {audit_id}) on {run.audit_mode} '{audit_label}'. "
            f"You found {len(_findings)} findings and ran {len(_probes)} probes. "
            f"The human reviewer wants to discuss your results. Answer their questions, "
            f"and if they ask you to re-probe or investigate further, use your tools."
        )
        auditor(summary)

    _interactive_loop(
        auditor, audit_label, config, audit_id=audit_id, token_capture=token_capture
    )


def _interactive_loop(
    auditor: Agent,
    lens: str,
    config: AuditConfig,
    audit_id: str | None = None,
    token_capture: TokenUsageCapture | None = None,
) -> None:
    """Human-in-the-loop conversation with the auditor agent."""
    from packages.tests.eval.harness.auditor.store import (
        load_audit_run,
        save_audit_run,
        save_session,
    )

    effective_id = audit_id or "interactive"
    findings_before = len(_findings)
    probes_before = len(_probes)

    print(f"\n{'─' * 60}")
    active = _current_context()
    unit = "seed" if active.mode == "seed" else "lens"
    print(f"Interactive audit session ({unit}: {lens})")
    print(f"  Budget remaining: {config.budget.remaining_probes} probes")
    print("  Type your message to steer the auditor. Ctrl+D or 'exit' to end.")
    print(f"{'─' * 60}\n")

    while True:
        try:
            user_input = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break

        if not user_input or user_input.lower() in ("exit", "quit", "q"):
            break

        auditor(user_input)
        print()

    # Save session snapshot for future resume
    snapshot = auditor.take_snapshot(preset="session")
    save_session(
        effective_id,
        snapshot.model_dump()
        if hasattr(snapshot, "model_dump")
        else {
            "scope": snapshot.scope,
            "schema_version": snapshot.schema_version,
            "data": snapshot.data,
            "app_data": snapshot.app_data,
        },
    )

    # Persist updated findings/probes back to the audit run
    new_findings = len(_findings) - findings_before
    new_probes = len(_probes) - probes_before
    auditor_usage = token_capture.usage_rollups if token_capture else []
    new_input_tokens = total_input_tokens(auditor_usage)
    new_output_tokens = total_output_tokens(auditor_usage)

    if audit_id and (
        new_findings > 0
        or new_probes > 0
        or new_input_tokens > 0
        or new_output_tokens > 0
    ):
        run = load_audit_run(audit_id)
        if run:
            run.findings = list(_findings)
            run.probes = list(_probes)
            run.budget_consumed = config.budget
            if active.mode == "lens" and lens and lens not in run.lenses:
                run.lenses.append(lens)
            new_probe_usage = [p.usage_rollups for p in _probes[probes_before:]]
            if run.usage_rollups:
                run.usage_rollups = merge_rollups(
                    run.usage_rollups, auditor_usage, *new_probe_usage
                )
            else:
                run.usage_rollups = merge_rollups(
                    auditor_usage, *(p.usage_rollups for p in _probes)
                )
            save_audit_run(run)
            print(
                f"  Updated audit {audit_id}: +{new_findings} findings, "
                f"+{new_probes} probes, "
                f"+{new_input_tokens + new_output_tokens} auditor tokens"
            )

    print(
        f"\nSession saved. Resume with: uv run python -m packages.tests.eval.harness audit {effective_id}"
    )

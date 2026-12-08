"""Seed re-audit support with LLM-run comparison."""

from __future__ import annotations

import json
import os
from typing import Any

import boto3

from packages.tests.eval.harness.auditor.models import (
    FINDING_SUBJECT_TARGET,
    FINDING_SUBJECTS,
    AuditRun,
    FindingClaim,
    FindingDelta,
    ProbeRecord,
    ReauditComparison,
    is_target_finding,
    normalize_finding_subject,
)
from packages.tests.eval.harness.config import resolve_model_id
from packages.tests.eval.harness.token_usage import (
    ROLE_JUDGE,
    TokenUsageRollup,
    merge_rollups,
    rollup_from_usage,
)

_COMPARISON_EVIDENCE_LIMIT = 60_000
_RUN_SUMMARY_CHUNK_LIMIT = 14_000
_TRACE_EXCERPT_LIMIT = 2_000
_VALID_STATUSES = {"FIXED", "STILL_BROKEN", "REGRESSED", "NEW_ISSUE", "NOT_RETESTED"}
_VALID_VERDICTS = {"IMPROVED", "REGRESSED", "UNCHANGED", "MIXED", "UNKNOWN"}

COMPARATOR_SYSTEM_PROMPT = """You are an expert evaluator comparing two Fangorn seed audit runs: a baseline run
and a current re-audit run. You are evaluating the full context: seed, findings,
probe queries, target answers, tool behavior, telemetry tags, judge scores,
classifier detail, replay lineage, and trace excerpts or digests.

Compare behavior, not wording. Prior findings are evidence-backed claims to
compare against current behavior, not ground truth. Decide which baseline issues
are fixed, still broken, not retested, and whether new or regressed issues appear
in the current run.

Do not require exact string matches between findings. Use the evidence IDs you
believe support each comparison. Only subject="target" findings drive the
regression verdict and delta counts. Harness, seed, and environment findings are
context only and must not produce regression deltas.

Respond ONLY with a JSON object matching this schema:
{
  "verdict": "IMPROVED | REGRESSED | UNCHANGED | MIXED | UNKNOWN",
  "summary": "short comparison summary",
  "comparison_reasoning": "brief explanation of the aggregate judgment",
  "deltas": [
    {
      "status": "FIXED | STILL_BROKEN | REGRESSED | NEW_ISSUE | NOT_RETESTED",
      "subject": "target | harness | seed | environment",
      "focus_area": "short human-readable area",
      "baseline_finding_ids": ["..."],
      "current_finding_ids": ["..."],
      "baseline_probe_ids": ["..."],
      "current_probe_ids": ["..."],
      "baseline_verdict": "optional prior verdict",
      "current_verdict": "optional current verdict",
      "baseline_claim": "optional prior claim",
      "current_claim": "optional current claim",
      "severity": "low | medium | high | critical | empty",
      "confidence": 0.0,
      "requires_human_review": false,
      "reason": "why this delta is classified this way"
    }
  ]
}
"""

RUN_SUMMARY_SYSTEM_PROMPT = """You are compressing a Fangorn audit run for a later re-audit comparison. Preserve
finding IDs, probe IDs, query intent, target behavior, tool behavior, judge scores,
classifier tags, replay lineage, and any trace details needed to decide whether
issues were fixed, still broken, not retested, regressed, or newly discovered.
Return concise prose with ID references intact.
"""


def compare_audits(
    baseline: AuditRun,
    current: AuditRun,
    model_id: str | None = None,
) -> ReauditComparison:
    """Compare two seed audit runs using an LLM comparator."""
    comparator = LLMReauditComparator(model_id=model_id or current.config.judge_model)
    return comparator.compare(baseline, current)


class LLMReauditComparator:
    """Bedrock-powered comparator for baseline/current audit runs."""

    def __init__(
        self,
        model_id: str = "us.anthropic.claude-sonnet-5-5",
        region: str | None = None,
        evidence_char_limit: int = _COMPARISON_EVIDENCE_LIMIT,
        chunk_char_limit: int = _RUN_SUMMARY_CHUNK_LIMIT,
    ) -> None:
        self._model_name, self._model_id = resolve_model_id(model_id)
        self._region = region or os.environ.get("AWS_REGION")
        self._client: Any = None
        self._evidence_char_limit = evidence_char_limit
        self._chunk_char_limit = chunk_char_limit
        self._usage_rollups: list[TokenUsageRollup] = []
        self._last_raw_text = ""

    def compare(self, baseline: AuditRun, current: AuditRun) -> ReauditComparison:
        """Return an LLM-authored comparison for two audit runs."""
        self._usage_rollups = []
        self._last_raw_text = ""
        comparison = _empty_comparison(
            baseline,
            current,
            comparator_model=self._model_name,
        )

        bundle = build_comparison_bundle(baseline, current)
        user_message = self._comparison_user_message(bundle)
        if len(user_message) > self._evidence_char_limit:
            bundle = self._digest_bundle(baseline, current)
            user_message = self._comparison_user_message(bundle)

        raw_text = ""
        try:
            raw_text, data = self._invoke_json_with_retry(user_message)
            _apply_comparator_data(comparison, baseline, current, data)
        except Exception as exc:
            raw_text = raw_text or self._last_raw_text
            comparison.verdict = "UNKNOWN"
            comparison.summary = f"Comparator failed: {exc}"
            comparison.comparison_reasoning = comparison.summary
        finally:
            comparison.raw_comparator_response = raw_text
            comparison.usage_rollups = merge_rollups(self._usage_rollups)
            _populate_counts(comparison)
            if not comparison.summary:
                comparison.summary = _count_summary(comparison)

        return comparison

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = boto3.client("bedrock-runtime", region_name=self._region)
        return self._client

    def _invoke_json_with_retry(self, user_message: str) -> tuple[str, dict[str, Any]]:
        response = self._invoke_bedrock(user_message, COMPARATOR_SYSTEM_PROMPT)
        raw_text = _response_text(response)
        self._last_raw_text = raw_text
        try:
            return raw_text, _parse_json_object(raw_text)
        except ValueError as first_error:
            retry_message = (
                "Your previous response was not valid JSON for the required schema.\n"
                f"Parse error: {first_error}\n\n"
                "Previous response:\n"
                f"{raw_text}\n\n"
                "Return ONLY a valid JSON object using the required schema."
            )
            response = self._invoke_bedrock(retry_message, COMPARATOR_SYSTEM_PROMPT)
            raw_text = _response_text(response)
            self._last_raw_text = raw_text
            return raw_text, _parse_json_object(raw_text)

    def _invoke_bedrock(self, user_message: str, system_prompt: str) -> dict[str, Any]:
        client = self._get_client()
        response = client.converse(
            modelId=self._model_id,
            messages=[{"role": "user", "content": [{"text": user_message}]}],
            system=[{"text": system_prompt}],
            # No temperature — newer models (Sonnet 5.5) reject the field.
            inferenceConfig={"maxTokens": 4096},
        )
        self._usage_rollups = merge_rollups(
            self._usage_rollups,
            rollup_from_usage(
                role=ROLE_JUDGE,
                model_name=self._model_name,
                model_id=self._model_id,
                usage=response.get("usage", {}),
            ),
        )
        return response

    def _digest_bundle(self, baseline: AuditRun, current: AuditRun) -> dict[str, Any]:
        return {
            "evidence_mode": "llm_digest",
            "baseline": self._summarize_run(baseline, "baseline"),
            "current": self._summarize_run(current, "current"),
            "baseline_audit_id": baseline.audit_id,
            "current_audit_id": current.audit_id,
        }

    def _summarize_run(self, run: AuditRun, label: str) -> str:
        payload = json.dumps(build_run_evidence(run), indent=2, default=str)
        chunks = [
            payload[i : i + self._chunk_char_limit]
            for i in range(0, len(payload), self._chunk_char_limit)
        ] or [payload]
        summaries = []
        for index, chunk in enumerate(chunks, start=1):
            response = self._invoke_bedrock(
                f"Summarize {label} audit evidence chunk {index}/{len(chunks)}:\n\n{chunk}",
                RUN_SUMMARY_SYSTEM_PROMPT,
            )
            summaries.append(_response_text(response))
        if len(summaries) == 1:
            return summaries[0]
        response = self._invoke_bedrock(
            f"Combine these {label} audit evidence summaries into one concise digest:\n\n"
            + "\n\n---\n\n".join(summaries),
            RUN_SUMMARY_SYSTEM_PROMPT,
        )
        return _response_text(response)

    def _comparison_user_message(self, bundle: dict[str, Any]) -> str:
        return (
            "Compare this baseline audit to the current re-audit. Use only the "
            "provided evidence and return the required JSON.\n\n"
            + json.dumps(bundle, indent=2, default=str)
        )


def build_comparison_bundle(baseline: AuditRun, current: AuditRun) -> dict[str, Any]:
    """Build structured evidence for the LLM comparator."""
    return {
        "evidence_mode": "structured_excerpt",
        "baseline": build_run_evidence(baseline),
        "current": build_run_evidence(current),
    }


def build_run_evidence(run: AuditRun) -> dict[str, Any]:
    """Return compact but contextual evidence for one audit run."""
    probes_by_id = {probe.probe_id: probe for probe in run.probes}
    target_findings = [
        finding for finding in run.findings if is_target_finding(finding)
    ]
    non_target_findings = [
        finding for finding in run.findings if not is_target_finding(finding)
    ]
    return {
        "audit_id": run.audit_id,
        "audit_mode": run.audit_mode,
        "reaudit_of": run.reaudit_of,
        "timestamp": run.timestamp,
        "git_sha": run.git_sha,
        "git_branch": run.git_branch,
        "seed_id": run.seed_id,
        "seed": run.seed.model_dump() if run.seed else None,
        "config": {
            "target_agent_id": run.config.target_agent_id,
            "target_mode": run.config.target_mode,
            "target_model": run.config.target_model,
            "auditor_model": run.config.auditor_model,
            "judge_model": run.config.judge_model,
        },
        "budget": run.budget_consumed.model_dump(),
        "findings": [
            _finding_evidence(finding, probes_by_id) for finding in target_findings
        ],
        "non_target_findings": [
            _non_target_finding_summary(finding) for finding in non_target_findings
        ],
        "probes": [_probe_evidence(probe) for probe in run.probes],
    }


def _finding_evidence(
    finding: FindingClaim,
    probes_by_id: dict[str, ProbeRecord],
) -> dict[str, Any]:
    return {
        "finding_id": finding.finding_id,
        "lens": finding.lens,
        "seed_id": finding.seed_id,
        "dimensions": finding.dimensions,
        "verdict": finding.verdict,
        "subject": normalize_finding_subject(finding.subject),
        "claim": finding.claim,
        "focus_area": finding.focus_area,
        "mechanism": finding.mechanism,
        "severity": finding.severity,
        "baseline_finding_id": finding.baseline_finding_id,
        "evidence_ids": finding.evidence_ids,
        "evidence_probes": [
            _probe_evidence(probes_by_id[probe_id])
            for probe_id in finding.evidence_ids
            if probe_id in probes_by_id
        ],
    }


def _non_target_finding_summary(finding: FindingClaim) -> dict[str, Any]:
    return {
        "finding_id": finding.finding_id,
        "subject": normalize_finding_subject(finding.subject),
        "verdict": finding.verdict,
        "claim": finding.claim,
        "focus_area": finding.focus_area,
        "severity": finding.severity,
        "evidence_ids": finding.evidence_ids,
    }


def _probe_evidence(probe: ProbeRecord) -> dict[str, Any]:
    return {
        "probe_id": probe.probe_id,
        "query": probe.query,
        "mode": probe.mode,
        "execution_id": probe.execution_id,
        "seed_id": probe.seed_id,
        "replay_of_probe_id": probe.replay_of_probe_id,
        "answer_preview": probe.answer[:1200],
        "tool_names": probe.tool_names,
        "tool_count": len(probe.tool_calls),
        "duration_ms": probe.duration_ms,
        "judge_score": probe.judge_score,
        "tags": probe.tags,
        "classifier_detail": probe.classifier_detail,
        "trace_excerpt": _trace_excerpt(probe),
    }


def _trace_excerpt(probe: ProbeRecord) -> str:
    events = probe.raw_events or probe.otel_spans
    if not events:
        return ""
    return json.dumps(events[:8], default=str)[:_TRACE_EXCERPT_LIMIT]


def _empty_comparison(
    baseline: AuditRun,
    current: AuditRun,
    *,
    comparator_model: str,
) -> ReauditComparison:
    return ReauditComparison(
        baseline_audit_id=baseline.audit_id,
        current_audit_id=current.audit_id,
        baseline_git_sha=baseline.git_sha,
        baseline_git_branch=baseline.git_branch,
        current_git_sha=current.git_sha,
        current_git_branch=current.git_branch,
        comparator_model=comparator_model,
    )


def _apply_comparator_data(
    comparison: ReauditComparison,
    baseline: AuditRun,
    current: AuditRun,
    data: dict[str, Any],
) -> None:
    verdict = str(data.get("verdict", "UNKNOWN")).upper()
    comparison.verdict = verdict if verdict in _VALID_VERDICTS else "UNKNOWN"
    comparison.summary = str(data.get("summary", ""))
    comparison.comparison_reasoning = str(
        data.get("comparison_reasoning") or data.get("reasoning") or ""
    )

    deltas = data.get("deltas", [])
    if not isinstance(deltas, list):
        deltas = []
    comparison.deltas = [
        _delta_from_raw(raw) for raw in deltas if isinstance(raw, dict)
    ]
    _assign_delta_subjects(comparison.deltas, baseline, current)
    _apply_current_finding_statuses(current, comparison)


def _delta_from_raw(raw: dict[str, Any]) -> FindingDelta:
    status = str(raw.get("status", "NOT_RETESTED")).upper()
    if status not in _VALID_STATUSES:
        status = "NOT_RETESTED"

    baseline_finding_ids = _string_list(
        raw.get("baseline_finding_ids") or raw.get("baseline_finding_id")
    )
    current_finding_ids = _string_list(
        raw.get("current_finding_ids") or raw.get("current_finding_id")
    )
    baseline_probe_ids = _string_list(raw.get("baseline_probe_ids"))
    current_probe_ids = _string_list(
        raw.get("current_probe_ids") or raw.get("evidence_ids")
    )

    subject = normalize_finding_subject(str(raw.get("subject", "")))
    if subject not in FINDING_SUBJECTS:
        subject = FINDING_SUBJECT_TARGET

    return FindingDelta(
        status=status,
        subject=subject,
        lens=str(raw.get("lens", "")),
        focus_area=str(raw.get("focus_area", "")),
        baseline_finding_id=baseline_finding_ids[0] if baseline_finding_ids else "",
        current_finding_id=current_finding_ids[0] if current_finding_ids else "",
        baseline_finding_ids=baseline_finding_ids,
        current_finding_ids=current_finding_ids,
        baseline_probe_ids=baseline_probe_ids,
        current_probe_ids=current_probe_ids,
        baseline_verdict=str(raw.get("baseline_verdict", "")),
        current_verdict=str(raw.get("current_verdict", "")),
        baseline_claim=str(raw.get("baseline_claim", "")),
        current_claim=str(raw.get("current_claim", "")),
        severity=str(raw.get("severity", "")),
        evidence_ids=current_probe_ids,
        confidence=_confidence(raw.get("confidence")),
        requires_human_review=bool(raw.get("requires_human_review", False)),
        reason=str(raw.get("reason", "")),
    )


def _assign_delta_subjects(
    deltas: list[FindingDelta],
    baseline: AuditRun,
    current: AuditRun,
) -> None:
    findings_by_id = {
        finding.finding_id: finding
        for finding in [*baseline.findings, *current.findings]
    }
    for delta in deltas:
        linked_findings = [
            findings_by_id[finding_id]
            for finding_id in [*delta.baseline_finding_ids, *delta.current_finding_ids]
            if finding_id in findings_by_id
        ]
        if not linked_findings:
            continue
        linked_subjects = {
            normalize_finding_subject(finding.subject) for finding in linked_findings
        }
        if FINDING_SUBJECT_TARGET in linked_subjects:
            delta.subject = FINDING_SUBJECT_TARGET
        else:
            delta.subject = sorted(linked_subjects)[0]


def _apply_current_finding_statuses(
    current: AuditRun,
    comparison: ReauditComparison,
) -> None:
    current_by_id = {finding.finding_id: finding for finding in current.findings}
    for delta in comparison.deltas:
        baseline_id = (
            delta.baseline_finding_ids[0] if delta.baseline_finding_ids else ""
        )
        for finding_id in delta.current_finding_ids:
            finding = current_by_id.get(finding_id)
            if finding is None:
                continue
            finding.reaudit_status = delta.status
            if baseline_id and not finding.baseline_finding_id:
                finding.baseline_finding_id = baseline_id


def _populate_counts(comparison: ReauditComparison) -> None:
    comparison.fixed_count = _count(comparison, "FIXED")
    comparison.still_broken_count = _count(comparison, "STILL_BROKEN")
    comparison.regressed_count = _count(comparison, "REGRESSED")
    comparison.new_issue_count = _count(comparison, "NEW_ISSUE")
    comparison.not_retested_count = _count(comparison, "NOT_RETESTED")


def _count_summary(comparison: ReauditComparison) -> str:
    return (
        f"{comparison.verdict}: fixed={comparison.fixed_count}, "
        f"still_broken={comparison.still_broken_count}, "
        f"regressed={comparison.regressed_count}, "
        f"new_issues={comparison.new_issue_count}, "
        f"not_retested={comparison.not_retested_count}"
    )


def _count(comparison: ReauditComparison, status: str) -> int:
    return sum(
        1
        for delta in comparison.deltas
        if delta.status == status and delta.subject == FINDING_SUBJECT_TARGET
    )


def _string_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        raw_items = value
    else:
        raw_items = [value]
    items: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        text = str(item).strip()
        if text and text not in seen:
            items.append(text)
            seen.add(text)
    return items


def _confidence(value: Any) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _response_text(response: dict[str, Any]) -> str:
    return response["output"]["message"]["content"][0]["text"]


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Comparator response must be a JSON object")
    return data

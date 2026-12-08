"""Telemetry classifier for probe results (corrected per R2/R3).

Unlike the POC, this classifier:
- Reads real `status` and `duration_ms` from tool_calls (R2)
- Detects THRASH from the actual call sequence: a domain tool returned
  status=success/called, then >=N further discovery calls without invoking it (R3)
- Distinguishes SLOW from TIMEOUT (deadline-hit vs agent giving up)
- Detects PROMISED-BUT-ABSENT (synthesis-delivery defect the POC missed)
"""

from __future__ import annotations

META_TOOLS = frozenset({
    "discover_tools",
    "xylem-workspace_SearchTools",
    "xylem-workspace_ListRegisteredServers",
    "xylem-workspace_ListWorkspaceDatasets",
})

THRASH_THRESHOLD = 8
SLOW_THRESHOLD_MS = 60_000


def classify(
    answer: str,
    tool_calls: list[dict],
    duration_ms: int,
    error: str | None,
    deadline_hit: bool = False,
) -> dict:
    """Classify a probe result into telemetry tags.

    Args:
        answer: The agent's final answer.
        tool_calls: Tool calls in execution order.
        duration_ms: Wall-clock duration of the probe.
        error: First error recorded for the probe, if any.
        deadline_hit: Whether the runner's poll deadline cut the execution off.
            Tags TIMEOUT at any duration; SLOW applies only to a run that
            completed over ``SLOW_THRESHOLD_MS``. The two are exclusive.

    Returns:
        Dict with a ``tags`` list and supporting ``detail``.
    """
    tags: list[str] = []
    detail: dict = {}

    if error and _is_infra_error(error):
        tags.append("INFRA")
        return {"tags": tags, "detail": detail}

    meta_calls, domain_successes, thrash_detected = _analyze_sequence(tool_calls)
    detail["meta_calls"] = meta_calls
    detail["domain_successes"] = domain_successes
    detail["total_tools"] = len(tool_calls)

    if thrash_detected:
        tags.append("THRASH")
        detail["thrash_reason"] = "domain tool succeeded then re-discovery continued"

    if deadline_hit:
        tags.append("TIMEOUT")
    elif duration_ms > SLOW_THRESHOLD_MS:
        tags.append("SLOW")

    if not answer.strip():
        tags.append("EMPTY")
    elif _promised_but_absent(answer):
        tags.append("PROMISED-BUT-ABSENT")

    if not tags:
        tags.append("OK")

    return {"tags": tags, "detail": detail}


def _is_infra_error(error: str) -> bool:
    infra_markers = (
        "ContextWindowOverflow",
        "AgentDefinition",
        "401",
        "Unauthorized",
        "ExpiredToken",
        "ExpiredTokenException",
    )
    return any(m in error for m in infra_markers)


def _analyze_sequence(tool_calls: list[dict]) -> tuple[int, int, bool]:
    """Walk the tool-call sequence looking for found-then-abandoned.

    Returns (meta_call_count, domain_success_count, thrash_detected).
    """
    meta_calls = 0
    domain_successes = 0
    thrash_detected = False
    discovery_after_success = 0

    for tc in tool_calls:
        name = tc.get("name", "")
        status = tc.get("status", "")
        is_meta = name in META_TOOLS or name.startswith("discover")

        if is_meta:
            meta_calls += 1
            if domain_successes > 0:
                discovery_after_success += 1
        else:
            if status in ("called", "success", "ok", ""):
                domain_successes += 1
                discovery_after_success = 0

    if domain_successes > 0 and discovery_after_success >= THRASH_THRESHOLD:
        thrash_detected = True

    return meta_calls, domain_successes, thrash_detected


def _promised_but_absent(answer: str) -> bool:
    """Detect answers that promise data but deliver nothing.

    e.g. "here are the exact numbers:" followed by empty content.
    """
    payoff_markers = [
        "here are the exact",
        "here are the results",
        "here is the summary",
        "## Results",
        "## Statistics",
        "## Summary\n\n##",
    ]
    for marker in payoff_markers:
        idx = answer.lower().find(marker.lower())
        if idx >= 0:
            after = answer[idx + len(marker) :].strip()
            if len(after) < 20:
                return True
    return False

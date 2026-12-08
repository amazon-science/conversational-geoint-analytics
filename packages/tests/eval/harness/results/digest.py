"""Compact, LLM-friendly digest of an eval run.

The raw run JSON (``run_full.json``) is large and dominated by full tool-call
output blobs — poor input for an LLM. This distills a run to the signal an
analyst (human or model) actually needs per scenario: the query, the final
answer, the tool *sequence* (name + status + duration + a short output preview,
not the whole blob), judge scores/reasoning, deterministic diagnostics, and the
token metrics. Emits Markdown (default) or slim JSON.

Usage (CLI): ``python -m packages.tests.eval.harness digest <run.json> [--format md|json]``
"""

from __future__ import annotations

import json
from typing import Any

from packages.tests.eval.harness.results.models import EvalResult, EvalRun

# Truncation budgets — keep the digest small enough to feed to an LLM whole.
_ANSWER_CHARS = 600
_TOOL_OUTPUT_CHARS = 160
_JUDGE_REASON_CHARS = 300
_ARGS_CHARS = 100


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _is_error(call: dict[str, Any]) -> bool:
    status = str(call.get("status", "")).lower()
    if status in ("error", "failed"):
        return True
    out = str(call.get("output") or call.get("result") or "").lower()
    return any(k in out for k in ("traceback", "error", "not found", "failed"))


def _tool_line(call: dict[str, Any]) -> str:
    """One tool call: name, status, duration, args/output preview for errors."""
    name = call.get("name", "?")
    status = call.get("status", "?")
    dur = call.get("duration_ms")
    dur_s = f" {dur}ms" if isinstance(dur, int) else ""
    err = _is_error(call)
    mark = "✗" if err else "✓"
    status_s = f" [{status}]" if status and status != "?" else ""
    line = f"{mark} {name}{status_s}{dur_s}"
    if err:
        out = call.get("output") or call.get("result") or ""
        args = call.get("input") or call.get("arguments") or call.get("tool_args")
        if args:
            line += f" args={_clip(json.dumps(args, default=str), _ARGS_CHARS)}"
        if out:
            line += f" → {_clip(out, _TOOL_OUTPUT_CHARS)}"
    return line


def _scenario_digest(r: EvalResult) -> dict[str, Any]:
    tools = r.tool_calls or []
    errored = sum(1 for c in tools if _is_error(c))
    judge = r.scores[0] if r.scores else None
    return {
        "scenario_id": r.scenario_id,
        "run_index": r.run_index,
        "passed": r.passed,
        "score": r.composite_score,
        "failure_class": r.failure_class,
        "tokens": {
            "input": r.input_tokens,
            "output": r.output_tokens,
            "peak_input": r.peak_input_tokens,
        },
        "tool_count": len(tools),
        "errored_tool_calls": errored,
        "answer": _clip(r.answer, _ANSWER_CHARS),
        "tools": [_tool_line(c) for c in tools],
        "diagnostics": r.diagnostics,
        "judge": None
        if judge is None
        else {
            "dimensions": judge.dimensions,
            "overall": judge.overall,
            "reasoning": _clip(judge.reasoning, _JUDGE_REASON_CHARS),
        },
        "errors": r.errors,
    }


def build_json_digest(run: EvalRun) -> dict[str, Any]:
    """Slim, structured digest of a run (LLM- and diff-friendly)."""
    stability = run.scenario_pass_stability()
    return {
        "dataset": run.dataset,
        "model": run.model_name,
        "mode": run.config.get("mode"),
        "runs_per_scenario": run.config.get("runs_per_scenario", 1),
        "scenarios": run.total_scenarios,
        "pass_rate": round(run.pass_rate, 3),
        "mean_score": round(run.mean_score, 2),
        "peak_input_tokens": run.peak_input_tokens,
        "flaky_scenarios": run.flaky_scenarios,
        "pass_stability": {k: f"{p}/{t}" for k, (p, t) in stability.items()},
        "results": [_scenario_digest(r) for r in run.results],
    }


def build_markdown_digest(run: EvalRun) -> str:
    """Human/LLM-readable Markdown digest of a run."""
    lines: list[str] = []
    peak = run.peak_input_tokens
    # Live runs carry only cumulative per-execution usage, so no per-call peak
    # is known (0); show the figure only when a run actually measured one.
    peak_part = ""
    if peak:
        fits = "fits" if peak <= 200_000 else "EXCEEDS"
        peak_part = f"peak single-turn {peak:,} ({fits} 200K) · "
    lines.append(f"# Eval digest — {run.dataset} / {run.model_name}")
    lines.append("")
    lines.append(
        f"pass_rate **{run.pass_rate:.0%}** ({sum(1 for r in run.results if r.passed)}"
        f"/{run.total_scenarios}) · mean {run.mean_score:.2f}/5 · "
        f"{peak_part}"
        f"runs/scenario {run.config.get('runs_per_scenario', 1)}"
    )
    if run.flaky_scenarios:
        lines.append(f"flaky: {', '.join(run.flaky_scenarios)}")
    lines.append("")

    for r in run.results:
        tag = "PASS" if r.passed else "FAIL"
        idx = f" (run {r.run_index + 1})" if r.run_index else ""
        fc = f" · {r.failure_class}" if r.failure_class else ""
        lines.append(f"## {r.scenario_id}{idx} — {tag} {r.composite_score:.1f}/5{fc}")
        lines.append(
            f"tokens: in {r.input_tokens:,} / out {r.output_tokens:,} / "
            f"peak {r.peak_input_tokens:,} · tools {len(r.tool_calls)} "
            f"({sum(1 for c in r.tool_calls if _is_error(c))} errored)"
        )
        lines.append(f"**answer:** {_clip(r.answer, _ANSWER_CHARS)}")
        if r.tool_calls:
            lines.append("**tools:**")
            lines += [f"- {_tool_line(c)}" for c in r.tool_calls]
        if r.diagnostics:
            lines.append(f"**diagnostics:** {'; '.join(r.diagnostics)}")
        if r.scores:
            j = r.scores[0]
            dims = ", ".join(f"{k}={v:g}" for k, v in j.dimensions.items())
            lines.append(f"**judge:** {dims}")
            if j.reasoning:
                lines.append(f"> {_clip(j.reasoning, _JUDGE_REASON_CHARS)}")
        lines.append("")
    return "\n".join(lines)

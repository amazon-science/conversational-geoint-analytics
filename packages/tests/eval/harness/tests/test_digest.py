"""Tests for the compact run digest (LLM-friendly extract)."""

from __future__ import annotations

import json

from packages.tests.eval.harness.results.digest import (
    build_json_digest,
    build_markdown_digest,
)
from packages.tests.eval.harness.results.models import EvalResult, EvalRun, JudgeScore


def _run() -> EvalRun:
    return EvalRun(
        run_id="r1",
        timestamp="2026-07-07T03:00:00+00:00",
        model_id="m",
        model_name="sonnet-4.6",
        dataset="golden",
        config={"mode": "chat", "runs_per_scenario": 2},
        results=[
            EvalResult(
                scenario_id="sql_x",
                model_id="m",
                answer="A" * 2000,
                tool_calls=[
                    {
                        "name": "execute_python",
                        "status": "error",
                        "input": {"code": "x"},
                        "output": "Traceback ... TypeError: string indices",
                        "duration_ms": 90,
                    },
                    {
                        "name": "RunSQLQuery",
                        "status": "complete",
                        "output": "ok",
                        "duration_ms": 30,
                    },
                ],
                tool_names=["execute_python", "RunSQLQuery"],
                input_tokens=250_000,
                output_tokens=900,
                peak_input_tokens=250_000,
                composite_score=2.0,
                passed=False,
                run_index=0,
                scores=[
                    JudgeScore(
                        judge_name="llm",
                        dimensions={"correctness": 2},
                        overall=2.0,
                        reasoning="R" * 800,
                    )
                ],
                diagnostics=["CODE: tool execute_python failed (server bug)"],
            ),
            EvalResult(
                scenario_id="sql_x",
                model_id="m",
                answer="fine",
                tool_calls=[
                    {"name": "RunSQLQuery", "status": "complete", "output": "ok"}
                ],
                tool_names=["RunSQLQuery"],
                composite_score=4.0,
                passed=True,
                run_index=1,
            ),
        ],
    )


def test_json_digest_shape_and_stability():
    d = build_json_digest(_run())
    assert d["dataset"] == "golden"
    assert d["pass_stability"]["sql_x"] == "1/2"
    assert d["peak_input_tokens"] == 250_000
    assert len(d["results"]) == 2
    # answer is truncated, not the full 2000 chars
    assert len(d["results"][0]["answer"]) < 700
    assert d["results"][0]["errored_tool_calls"] == 1
    # round-trips as JSON
    json.dumps(d)


def test_markdown_digest_has_signal_and_flags_200k():
    md = build_markdown_digest(_run())
    assert "pass_rate" in md
    assert "EXCEEDS 200K" in md  # peak 250k
    assert "sql_x" in md
    assert "✗ execute_python" in md  # errored tool flagged
    assert "CODE:" in md  # diagnostics surfaced
    # full 2000-char answer must not appear verbatim (it is clipped)
    assert "A" * 700 not in md


def test_markdown_digest_omits_unmeasured_peak():
    # Live runs carry only cumulative usage, so peak is 0 (unknown), not "fits".
    run = _run()
    for r in run.results:
        r.peak_input_tokens = 0
    md = build_markdown_digest(run)
    assert "peak single-turn" not in md
    assert "200K" not in md

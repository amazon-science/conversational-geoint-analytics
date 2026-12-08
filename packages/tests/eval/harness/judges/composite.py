"""Composite judge — runs multiple judges and aggregates scores."""

from __future__ import annotations

from packages.tests.eval.harness.judges.base import Judge
from packages.tests.eval.harness.results.models import EvalResult, JudgeScore
from packages.tests.eval.harness.scenarios.models import EvalScenario
from packages.tests.eval.harness.token_usage import merge_rollups


class CompositeJudge:
    """Runs multiple judges and produces an aggregated score."""

    def __init__(self, judges: list[Judge]) -> None:
        self._judges = judges

    async def score(self, scenario: EvalScenario, result: EvalResult) -> JudgeScore:
        """Run all judges and average their scores."""
        scores: list[JudgeScore] = []
        for judge in self._judges:
            score = await judge.score(scenario, result)
            scores.append(score)

        if not scores:
            return JudgeScore(judge_name="composite", overall=0.0, passed=False)

        # Merge dimensions from all judges
        merged_dims: dict[str, list[float]] = {}
        for s in scores:
            for dim, val in s.dimensions.items():
                merged_dims.setdefault(dim, []).append(val)

        avg_dims = {k: sum(v) / len(v) for k, v in merged_dims.items()}
        avg_overall = sum(s.overall for s in scores) / len(scores)

        reasoning_parts = [
            f"[{s.judge_name}] {s.reasoning}" for s in scores if s.reasoning
        ]

        return JudgeScore(
            judge_name="composite",
            dimensions=avg_dims,
            overall=avg_overall,
            reasoning=" | ".join(reasoning_parts),
            passed=avg_overall >= 3.0,
            usage_rollups=merge_rollups(*(s.usage_rollups for s in scores)),
        )

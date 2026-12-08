"""Deterministic scorer for map-state scenarios (``ui_state`` / ``<map_state>``).

The harness stands in for the browser (``map_state_fixture.py``): it sends a
``ui_state`` whose one layer is titled with a word and number drawn per run.
That title exists only in the state the harness sent, so an answer naming it
proves the ``<map_state>`` block reached the agent and it read it rather than
guessing. Gates, opted into by ``ground_truth``:

- ``must_name_layer``: the answer names the layer title's word and number.
- ``must_name_style``: the answer names the layer's drawing style.
"""

from __future__ import annotations

from packages.tests.eval.harness.results.models import EvalResult, JudgeScore
from packages.tests.eval.harness.scenarios.models import EvalScenario


class MapStateScorer:
    """Score a map-state scenario on what the agent reported about the map."""

    name = "map_state"

    async def score(self, scenario: EvalScenario, result: EvalResult) -> JudgeScore:
        gt = scenario.ground_truth
        answer = result.answer.upper()
        checks: dict[str, bool] = {}
        if gt.get("must_name_layer", True):
            parts = result.map_state_codeword.split()
            checks["named_layer"] = bool(parts) and all(p in answer for p in parts)
        style = gt.get("must_name_style")
        if style:
            checks["named_style"] = str(style).upper() in answer

        passed = bool(checks) and all(checks.values())
        failed = [name for name, ok in checks.items() if not ok]
        return JudgeScore(
            judge_name=self.name,
            dimensions={name: 1.0 if ok else 0.0 for name, ok in checks.items()},
            overall=5.0 if passed else 1.0,
            reasoning=(
                f"codeword {result.map_state_codeword!r}; "
                + ("all gates met" if passed else f"failed: {failed}")
            ),
            passed=passed,
        )


__all__ = ["MapStateScorer"]

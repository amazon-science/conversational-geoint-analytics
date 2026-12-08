"""Base judge protocol."""

from __future__ import annotations

from typing import Protocol

from packages.tests.eval.harness.results.models import EvalResult, JudgeScore
from packages.tests.eval.harness.scenarios.models import EvalScenario


class Judge(Protocol):
    """Protocol for eval judges.

    Judges score a single (scenario, result) pair and return a JudgeScore.
    """

    async def score(self, scenario: EvalScenario, result: EvalResult) -> JudgeScore: ...

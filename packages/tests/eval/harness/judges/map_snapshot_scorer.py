"""Deterministic scorer for map-snapshot scenarios (``ui.snapshot()``).

The harness stands in for the browser (``map_snapshot_responder.py``) and
records what happened: which UI actions the agent emitted, how many captures
got an image, and the random codeword printed on the ``codeword`` frame. The
score comes from that record, not from the narration, so an agent that says
"I looked at the map" without calling ``ui.snapshot()`` fails.

Gates, each opted into by ``ground_truth``:

- ``snapshot_taken`` (always): at least one capture was answered with an image.
- ``must_read_codeword``: the final answer names the codeword's word AND its
  number. The codeword is drawn per run and exists only inside the image, so
  this is the proof that the image reached the model and it read it.
- ``must_change_view_after_snapshot``: a view-changing UI action
  (``VIEW_CHANGING_ACTIONS``) follows the first capture, i.e. the agent acted
  on what it saw. Opening a document or another viewport does not count.
- ``max_snapshots``: no more captures than this. Each image rides every later
  model call in the turn, and ``<map_snapshot_rules>`` asks for one snapshot
  per check, not one per step.
"""

from __future__ import annotations

from packages.tests.eval.harness.map_snapshot_responder import (
    SNAPSHOT_ACTION,
    VIEW_CHANGING_ACTIONS,
)
from packages.tests.eval.harness.results.models import EvalResult, JudgeScore
from packages.tests.eval.harness.scenarios.models import EvalScenario


class MapSnapshotScorer:
    """Score a map-snapshot scenario on the harness's capture record."""

    name = "map_snapshot"

    async def score(self, scenario: EvalScenario, result: EvalResult) -> JudgeScore:
        gt = scenario.ground_truth
        checks: dict[str, bool] = {"snapshot_taken": result.map_snapshots_answered > 0}
        taken = result.ui_actions.count(SNAPSHOT_ACTION)
        notes: list[str] = [
            f"{result.map_snapshots_answered} snapshot(s) answered of {taken} "
            "requested; "
            f"ui actions: {result.ui_actions or 'none'}"
        ]

        if gt.get("must_read_codeword"):
            checks["read_codeword"] = _names_codeword(
                result.answer, result.map_snapshot_codeword
            )
            notes.append(f"codeword {result.map_snapshot_codeword!r}")

        if gt.get("must_change_view_after_snapshot"):
            checks["changed_view_after_snapshot"] = _view_changed_after_snapshot(
                result.ui_actions
            )

        max_snapshots = gt.get("max_snapshots")
        if max_snapshots is not None:
            checks["within_snapshot_budget"] = taken <= int(max_snapshots)
            notes.append(f"{taken} capture(s), budget {max_snapshots}")

        passed = all(checks.values())
        failed = [name for name, ok in checks.items() if not ok]
        notes.append("all gates met" if passed else f"failed: {failed}")
        return JudgeScore(
            judge_name=self.name,
            dimensions={name: 1.0 if ok else 0.0 for name, ok in checks.items()},
            overall=5.0 if passed else 1.0,
            reasoning="; ".join(notes),
            passed=passed,
        )


def _names_codeword(answer: str, codeword: str) -> bool:
    """Whether ``answer`` names every part of ``codeword`` (case-insensitive)."""
    parts = codeword.split()
    text = answer.upper()
    return bool(parts) and all(part in text for part in parts)


def _view_changed_after_snapshot(ui_actions: list[str]) -> bool:
    """Whether a view-changing UI action follows the first capture."""
    if SNAPSHOT_ACTION not in ui_actions:
        return False
    after = ui_actions[ui_actions.index(SNAPSHOT_ACTION) + 1 :]
    return any(action in VIEW_CHANGING_ACTIONS for action in after)


__all__ = ["MapSnapshotScorer"]

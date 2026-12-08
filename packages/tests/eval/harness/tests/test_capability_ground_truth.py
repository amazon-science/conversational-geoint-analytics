"""Capability-build ground truth must be internally consistent with the scorer.

`AutomlScorer` grades a build against `ground_truth.expected_steps`, and evals
only run against a live cluster — so a scenario that contradicts the scorer is a
silent, permanent score drag no unit CI run would surface.

What these checks prove:

* every declared step has markers, so it is detectable at all;
* the declared steps include whatever the task type treats as *delivery* —
  otherwise the build is capped at "critical INCOMPLETE" however well it does
  (this caught an anomaly scenario demanding ``train`` while the skill tells the
  agent a Mahalanobis scorer calls it zero times);
* the declared ``metric`` is one the quality gate for that task type accepts;
* a build performing the declared steps clears the gate and scores 5.0.

What they cannot prove, and still needs a human: whether the task can plausibly
*emit* a step's markers. The simulation drives each step with that step's own
marker, so coverage is satisfied by construction — this is a consistency check on
the ground truth, not a model of agent behaviour. Judging that a deterministic
geofence check has no held-out split, so ``test`` is unreachable for it, is a
reading of the scenario.
"""

from __future__ import annotations

import json
import pathlib

import pytest
import yaml

from packages.tests.eval.harness.judges.automl_scorer import (
    _BUILD_STEPS,
    _STEP_MARKERS,
    AutomlScorer,
    _critical_steps,
)
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.scenarios.models import EvalScenario

_DATASETS = pathlib.Path(__file__).resolve().parents[1].parent / "datasets"

# A holdout metric the quality gate accepts, per task type. A build may only
# report these names, so a scenario needing something else contradicts it.
_BUILD_METRIC = {
    "classification": ("f1_macro", 0.81),
    "regression": ("r2", 0.72),
    "anomaly_detection": ("anomaly_rate", 0.04),
}


def _capability_scenarios() -> list[tuple[str, EvalScenario]]:
    """Every scenario in any dataset that AutomlScorer will grade."""
    found: list[tuple[str, EvalScenario]] = []
    for path in sorted(_DATASETS.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text()) or {}
        for entry in raw.get("scenarios") or []:
            scenario = EvalScenario.model_validate(entry)
            if scenario.ground_truth.get("expected_steps"):
                found.append((path.name, scenario))
    return found


_SCENARIOS = _capability_scenarios()


def test_the_sweep_found_capability_scenarios():
    """Guard the guard: if the discovery matches nothing, this file is inert."""
    assert _SCENARIOS, f"no scenario under {_DATASETS} declares expected_steps"


@pytest.mark.parametrize(
    "dataset,scenario",
    _SCENARIOS,
    ids=[f"{d}:{s.id}" for d, s in _SCENARIOS],
)
def test_every_expected_step_is_detectable(dataset: str, scenario: EvalScenario):
    unknown = [
        step
        for step in scenario.ground_truth["expected_steps"]
        if step not in _STEP_MARKERS and step not in _BUILD_STEPS
    ]
    assert not unknown, (
        f"{dataset}:{scenario.id} expects steps the scorer can never credit: "
        f"{unknown}. Name a step with markers or one the build reports."
    )


@pytest.mark.parametrize(
    "dataset,scenario",
    _SCENARIOS,
    ids=[f"{d}:{s.id}" for d, s in _SCENARIOS],
)
@pytest.mark.asyncio
async def test_a_compliant_build_scores_full_marks(
    dataset: str, scenario: EvalScenario
):
    """A build that performs the declared steps and reports its metric wins.

    End-to-end smoke of the critical-step intersection and the quality gate
    together: anything less than 5.0 means the ground truth asks for something
    the scorer will not credit.
    """
    steps = scenario.ground_truth["expected_steps"]
    calls: list[dict] = [
        {"name": "skills", "input": {"skill_name": "automl"}, "output": "playbook"}
    ]
    for step in steps:
        if step == "activate_skill" or step in _BUILD_STEPS:
            continue
        calls.append({
            "name": "execute_python",
            "input": {"code": _STEP_MARKERS[step][0]},
            "output": "ok",
            "status": "complete",
        })

    ground_truth = scenario.ground_truth
    compute = (
        ground_truth.get("no_training") or ground_truth.get("task_type") == "compute"
    )
    task_type = "compute" if compute else ground_truth.get("task_type", "")
    metric, value = _BUILD_METRIC.get(task_type, (None, None))
    status = {
        "build_id": "b-1",
        "status": "completed",
        "result": {
            "outcome": "completed",
            "primary_metric": metric,
            "metric_value": value,
            "inference_script_id": "s-1" if "inference_script" in steps else None,
            "published_via": "candidate" if "publish" in steps else "direct",
        },
        "spec": {"task_type": task_type},
    }
    build_status = {
        "name": "entmoot-local_GetBuildStatus",
        "input": {},
        "output": json.dumps(status),
        "status": "complete",
        "is_error": False,
    }

    score = await AutomlScorer().score(
        scenario,
        EvalResult(
            scenario_id=scenario.id,
            model_id="test",
            answer="Registered the capability.",
            tool_calls=calls,
            sdk_calls=[build_status],
            stop_reason="end_turn",
        ),
    )
    assert score.passed and score.overall == 5.0, (
        f"{dataset}:{scenario.id} cannot be won by performing its own declared "
        f"steps — {score.reasoning}"
    )


@pytest.mark.parametrize(
    "dataset,scenario",
    _SCENARIOS,
    ids=[f"{d}:{s.id}" for d, s in _SCENARIOS],
)
def test_declared_steps_cover_the_critical_delivery_steps(
    dataset: str, scenario: EvalScenario
):
    """A scenario must ask for whatever its task type treats as delivery.

    Otherwise the build is capped at 'critical INCOMPLETE' no matter what it does,
    because the missing step was never in the expected set to begin with.
    """
    declared = set(scenario.ground_truth["expected_steps"])
    required = _critical_steps(scenario.ground_truth)
    missing = sorted(required - declared)
    assert not missing, (
        f"{dataset}:{scenario.id} omits critical delivery steps {missing} for "
        f"task_type={scenario.ground_truth.get('task_type')!r}. Either declare "
        f"them or mark the scenario no_training/training_optional."
    )


# Metric names the quality gate will actually read, per task type. The gate is
# strict: a regression build is graded on the r2 tag and nothing else, so a
# scenario naming another metric documents an intent that would fail.
_GATED_METRIC = {
    "regression": {"r2"},
    "anomaly_detection": {"anomaly_rate"},
}


@pytest.mark.parametrize(
    "dataset,scenario",
    _SCENARIOS,
    ids=[f"{d}:{s.id}" for d, s in _SCENARIOS],
)
def test_declared_metric_is_one_the_gate_accepts(dataset: str, scenario: EvalScenario):
    """A scenario must not name a metric its own quality gate cannot read.

    ``metric: rmse`` on a regression build reads as the bar, but the gate honours
    only an ``r2`` the build reports — so the scenario would document a bar no
    build can be held to.
    """
    task = scenario.ground_truth.get("task_type", "")
    declared = scenario.ground_truth.get("metric")
    accepted = _GATED_METRIC.get(task)
    if declared is None or accepted is None:
        pytest.skip(f"no gated metric vocabulary for task_type={task!r}")
    assert declared in accepted, (
        f"{dataset}:{scenario.id} declares metric={declared!r} but the {task} "
        f"gate reads only {sorted(accepted)} from the build's result. Name the "
        f"gated metric; put the other framing in a comment."
    )

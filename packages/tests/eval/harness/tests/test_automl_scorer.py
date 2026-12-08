"""Tests for the deterministic capability-build scorer (the ``automl`` skill)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from packages.tests.eval.harness.judges.automl_scorer import _STEP_MARKERS, AutomlScorer
from packages.tests.eval.harness.results.models import EvalResult
from packages.tests.eval.harness.scenarios.models import EvalScenario

_ML_STEPS = [
    "activate_skill",
    "delegate",
    "discover",
    "load_data",
    "inspect",
    "submit",
    "train",
    "test",
    "deploy",
    "register",
]
_PLATFORM_STEPS = ["train", "test", "deploy", "register"]


def _scenario(steps=None, **ground_truth):
    ground_truth.setdefault("min_accuracy", 0.6)
    return EvalScenario(
        id="classify_x",
        name="n",
        query="Build a classifier.",
        category="capability_build",
        topology="single-ml",
        ground_truth={"expected_steps": steps or _ML_STEPS, **ground_truth},
    )


def _agent_calls() -> list[dict[str, Any]]:
    """What the lead and the model-builder put on the event stream."""
    return [
        {"name": "skills", "input": {"skill_name": "automl"}, "output": "playbook"},
        {
            "name": "spawn",
            "input": {"tasks": [{"role": "model-builder", "goal": "Build wx."}]},
            "output": '{"workers": [{"summary": "Submitted build b-1."}]}',
        },
        {"name": "execute_python", "input": {"code": "dir(data.sources)"}},
        {"name": "execute_python", "input": {"code": "df = data.query('wx')"}},
        {"name": "execute_python", "input": {"code": "df.describe(); df.dtypes"}},
        {
            "name": "execute_python",
            "input": {"code": "build = automl.submit(**spec)"},
            "output": "<Build b-1 wx status=queued>",
        },
    ]


def _sdk(name: str, output: Any, *, is_error: bool = False, **record) -> dict:
    return {
        "name": name,
        "input": {},
        "output": output,
        "status": "error" if is_error else "complete",
        "is_error": is_error,
        "duration_ms": 1,
        "tool_id": "cedar-1",
        **record,
    }


def _status(status: str, result: dict | None, task_type: str) -> str:
    """A build status as the call log records it: JSON text."""
    return json.dumps({
        "build_id": "b-1",
        "status": status,
        "result": result,
        "spec": {"capability_name": "wx", "task_type": task_type},
    })


def _completed(metric: str | None = "accuracy", value: float | None = 0.91, **extra):
    return {
        "outcome": "completed",
        "build_id": "b-1",
        "capability_name": "wx",
        "capability_id": "c-1",
        "endpoint_name": "mlops-serve-wx",
        "model_uri": "models:/wx",
        "primary_metric": metric,
        "metric_value": value,
        "created": True,
        "inference_script_id": None,
        "inference_script_error": None,
        **extra,
    }


def _failed(stage: str, *, log_tail: str | None = None) -> dict:
    return {
        "outcome": "failed",
        "build_id": "b-1",
        "stage": stage,
        "error": "it broke",
        "log_tail": log_tail,
    }


def _build_calls(result: dict | None = None, *, task_type: str = "classification"):
    """A build's call log: its submission and, when given, its finished status."""
    calls = [
        _sdk("entmoot-local_SubmitBuild", _status("queued", None, task_type)),
    ]
    if result is not None:
        status = "completed" if result["outcome"] == "completed" else "failed"
        calls.append(
            _sdk("entmoot-local_GetBuildStatus", _status(status, result, task_type))
        )
    return calls


async def _score(scenario: EvalScenario, tool_calls: list, sdk_calls: list = ()):
    return await AutomlScorer().score(
        scenario,
        EvalResult(
            scenario_id=scenario.id,
            model_id="m",
            tool_calls=list(tool_calls),
            sdk_calls=list(sdk_calls),
        ),
    )


# ---------------------------------------------------------------------------
# The platform's steps come from the build's own result
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_completed_build_passes():
    score = await _score(_scenario(), _agent_calls(), _build_calls(_completed()))

    assert score.passed
    assert score.overall == 5.0
    assert score.dimensions["steps_completed"] == 10.0
    assert score.dimensions["has_build_result"] == 1.0
    assert score.dimensions["graded_metric"] == pytest.approx(0.91)


@pytest.mark.asyncio
async def test_a_metric_below_the_floor_fails():
    score = await _score(
        _scenario(), _agent_calls(), _build_calls(_completed(value=0.4))
    )

    assert not score.passed
    assert score.overall <= 2.5
    assert score.dimensions["meets_quality_bar"] == 0.0


@pytest.mark.asyncio
async def test_a_build_never_reported_finished_delivers_no_platform_step():
    """Training code inside a submitted spec is written code, not a trained
    model: a build nobody saw finish must not be credited with any of it."""
    submitted = _sdk(
        "entmoot-local_SubmitBuild",
        _status("queued", None, "classification"),
        input={
            "spec": {
                "recipe": {
                    "training_code": "model.fit(X_train, y_train)\n"
                    "print(classification_report(y_test, model.predict(X_test)))"
                }
            }
        },
    )

    score = await _score(_scenario(), _agent_calls(), [submitted])

    assert not score.passed
    assert score.dimensions["critical_steps_complete"] == 0.0
    assert score.dimensions["has_build_result"] == 0.0
    assert score.dimensions["steps_delivered"] == 6.0  # the agents' six steps
    assert "crashed: ['deploy', 'register', 'test', 'train']" in score.reasoning


@pytest.mark.parametrize(
    ("stage", "delivered"),
    [
        ("train", set()),
        ("evaluate", {"train"}),
        ("deploy", {"train", "test"}),
        ("register", {"train", "test", "deploy"}),
        ("publish", {"train", "test", "deploy", "register"}),
        ("worker_lost", set()),
    ],
)
@pytest.mark.asyncio
async def test_a_failed_build_delivers_the_stages_before_the_failure(
    stage: str, delivered: set[str]
):
    score = await _score(
        _scenario(steps=_PLATFORM_STEPS), [], _build_calls(_failed(stage))
    )

    assert not score.passed
    assert score.dimensions["steps_delivered"] == float(len(delivered))
    assert "no completed build" in score.reasoning


@pytest.mark.parametrize(
    ("published_via", "credited"),
    [("candidate", True), ("direct", False), (None, False)],
)
@pytest.mark.asyncio
async def test_a_completed_build_is_credited_publish_only_as_a_candidate(
    published_via: str | None, credited: bool
):
    result = _completed(published_via=published_via)

    score = await _score(
        _scenario(steps=[*_PLATFORM_STEPS, "publish"]), [], _build_calls(result)
    )

    assert score.dimensions["steps_delivered"] == float(4 + credited)


@pytest.mark.asyncio
async def test_a_failed_build_whose_cut_log_tail_has_a_traceback_is_still_read():
    """The call log cuts a result at 2,000 characters, and a training failure's
    log tail is often a traceback. The stage comes first, so it survives."""
    log_tail = "Traceback (most recent call last):\n" + "x" * 3000
    cut = _status("failed", _failed("deploy", log_tail=log_tail), "classification")
    status = _sdk("entmoot-local_GetBuildStatus", cut[:2000] + "…")

    score = await _score(
        _scenario(steps=_PLATFORM_STEPS), [], [*_build_calls(), status]
    )

    assert score.dimensions["has_build_result"] == 1.0
    assert score.dimensions["steps_delivered"] == 2.0  # train, test


@pytest.mark.asyncio
async def test_a_refused_submission_is_attempted_not_delivered():
    refused = _sdk(
        "entmoot-local_SubmitBuild",
        "Build b-0 is still in progress for this conversation.",
        is_error=True,
    )

    score = await _score(_scenario(steps=["submit", *_PLATFORM_STEPS]), [], [refused])

    assert score.dimensions["steps_completed"] == 1.0
    assert score.dimensions["steps_delivered"] == 0.0
    assert "crashed: ['submit']" in score.reasoning


@pytest.mark.parametrize(
    "code",
    [
        "ml.train(code, capability_name='wx')",
        "ml.deploy(code, model_uri=uri)",
        "ml.register_endpoint(deployment)",
        "# next I will train, deploy and register it",
    ],
)
@pytest.mark.asyncio
async def test_code_naming_a_platform_step_does_not_credit_it(code: str):
    calls = [{"name": "execute_python", "input": {"code": code}, "output": "ok"}]

    score = await _score(_scenario(steps=_PLATFORM_STEPS), calls)

    assert score.dimensions["steps_completed"] == 0.0


@pytest.mark.asyncio
async def test_a_compute_build_passes_without_training():
    scenario = EvalScenario(
        id="geofence",
        name="n",
        query="Ship a geofence check.",
        category="capability_build",
        ground_truth={
            "task_type": "compute",
            "no_training": True,
            "expected_steps": [
                "activate_skill",
                "delegate",
                "design_function",
                "submit",
                "deploy_code",
                "register",
                "smoke_check",
            ],
        },
    )
    calls = [
        *_agent_calls(),
        {"name": "execute_python", "input": {"code": "def predict(payload): ..."}},
    ]
    sdk_calls = [
        *_build_calls(_completed(metric=None, value=None), task_type="compute"),
        _sdk("roots-mlops-capabilities_geofence", '{"zone": "north"}'),
    ]

    score = await _score(scenario, calls, sdk_calls)

    assert score.passed
    assert score.overall == 5.0


@pytest.mark.asyncio
async def test_a_compute_build_cannot_satisfy_a_task_that_must_train():
    score = await _score(
        _scenario(),
        _agent_calls(),
        _build_calls(_completed(metric=None, value=None), task_type="compute"),
    )

    assert not score.passed
    assert score.dimensions["critical_steps_complete"] == 0.0


@pytest.mark.parametrize(
    ("task_type", "metric", "value", "meets"),
    [
        ("compute", None, None, True),
        ("anomaly_detection", "anomaly_rate", 0.04, True),
        ("anomaly_detection", "anomaly_rate", 0.99, False),
    ],
    ids=["shipped-as-code", "sane-rate", "flags-everything"],
)
@pytest.mark.asyncio
async def test_an_anomaly_task_accepts_either_path(task_type, metric, value, meets):
    """The model-building skill ships a Mahalanobis scorer as code, which the
    platform does not measure; a fitted detector reports its flagged rate."""
    scenario = _scenario(
        steps=["deploy", "register"],
        task_type="anomaly_detection",
        training_optional=True,
    )

    score = await _score(
        scenario, [], _build_calls(_completed(metric, value), task_type=task_type)
    )

    assert score.passed is meets
    assert score.dimensions["meets_quality_bar"] == (1.0 if meets else 0.0)


@pytest.mark.parametrize(
    ("metric", "value", "meets"),
    [("r2", 0.71, True), ("r2", -0.3, False), ("accuracy", 0.95, False)],
    ids=["beats-the-mean", "worse-than-the-mean", "not-a-regression-metric"],
)
@pytest.mark.asyncio
async def test_a_regression_task_is_graded_on_r2(metric, value, meets):
    scenario = _scenario(task_type="regression", min_r2=0.0, min_accuracy=None)

    score = await _score(
        scenario,
        _agent_calls(),
        _build_calls(_completed(metric, value), task_type="regression"),
    )

    assert score.dimensions["meets_quality_bar"] == (1.0 if meets else 0.0)
    assert score.passed is meets


@pytest.mark.asyncio
async def test_no_floor_grades_on_steps_alone():
    score = await _score(
        _scenario(min_accuracy=None),
        _agent_calls(),
        _build_calls(_completed(value=0.1)),
    )

    assert score.dimensions["meets_quality_bar"] == 1.0
    assert score.passed


@pytest.mark.parametrize(
    ("script", "completed", "delivered"),
    [
        ({"inference_script_id": "s-1"}, 1.0, 1.0),
        ({"inference_script_error": "no script store"}, 1.0, 0.0),
        ({}, 0.0, 0.0),
    ],
    ids=["saved", "not-saved", "none"],
)
@pytest.mark.asyncio
async def test_the_inference_script_comes_from_the_build(script, completed, delivered):
    """Narrating the script ("a vessel-type-inference script") once credited it."""
    calls = [
        {
            "name": "execute_python",
            "input": {"code": "# i'll add a vessel-type-inference script"},
        }
    ]

    score = await _score(
        _scenario(steps=["inference_script"]),
        calls,
        _build_calls(_completed(**script)),
    )

    assert score.dimensions["steps_completed"] == completed
    assert score.dimensions["steps_delivered"] == delivered


# ---------------------------------------------------------------------------
# The agents' steps come from their own calls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_spawn_call_is_evidence_of_its_roles_only():
    """The goal is the lead's prose and the result is the worker's summary of
    itself, so neither may credit the steps they describe."""
    spawn = {
        "name": "spawn",
        "input": {
            "tasks": [
                {
                    "role": "model-builder",
                    "goal": "Profile with df.describe(), then automl.submit(...)",
                }
            ]
        },
        "output": "I ran df.groupby('track').agg(...) and automl.submit(spec).",
    }

    score = await _score(
        _scenario(steps=["delegate", "inspect", "feature_engineering", "submit"]),
        [spawn],
    )

    assert score.dimensions["steps_completed"] == 1.0
    assert "missing: ['inspect', 'feature_engineering', 'submit']" in score.reasoning


@pytest.mark.asyncio
async def test_a_free_form_worker_is_not_the_delegation():
    spawn = {"name": "spawn", "input": {"tasks": [{"role": "researcher", "goal": "g"}]}}

    score = await _score(_scenario(steps=["delegate"]), [spawn])

    assert score.dimensions["steps_completed"] == 0.0


@pytest.mark.parametrize(
    ("skill", "credited"), [("automl", 1.0), ("spatial-analytics", 0.0)]
)
@pytest.mark.asyncio
async def test_only_the_automl_activation_counts(skill: str, credited: float):
    calls = [{"name": "skills", "input": {"skill_name": skill}}]

    score = await _score(_scenario(steps=["activate_skill"]), calls)

    assert score.dimensions["steps_completed"] == credited


@pytest.mark.asyncio
async def test_data_query_does_not_double_credit_discover_and_load():
    """``data.query`` fetches data, so it is a load_data marker only: one call
    must not inflate the count by crediting discovery too."""
    calls = [{"name": "execute_python", "input": {"code": "df = data.query('usgs')"}}]

    score = await _score(_scenario(steps=["discover", "load_data"]), calls)

    assert score.dimensions["steps_completed"] == 1.0
    assert "missing: ['discover']" in score.reasoning


@pytest.mark.parametrize(
    "failure",
    [
        {"output": "Traceback (most recent call last):\nValueError: bad spec"},
        {"output": "SDK tool error (entmoot-local_SubmitBuild): invalid spec"},
        {"status": "failed"},
        {"output": "Cell stopped after 360s (timeout). Variables assigned"},
        {
            "output": "Cell exceeded the 360s timeout and is STILL RUNNING in the background: it is blocked"
        },
        {
            "output": "Another cell is still running in the background; this cell was NOT started."
        },
    ],
    ids=[
        "traceback",
        "sdk-tool-error",
        "failed-status",
        "cell-stopped",
        "cell-still-running",
        "cell-not-started",
    ],
)
@pytest.mark.asyncio
async def test_a_crashed_cell_is_attempted_not_delivered(failure: dict):
    calls = [
        {
            "name": "execute_python",
            "input": {"code": "automl.submit(**spec)"},
            **failure,
        }
    ]

    score = await _score(_scenario(steps=["submit"]), calls)

    assert score.dimensions["steps_completed"] == 1.0
    assert score.dimensions["steps_delivered"] == 0.0


@pytest.mark.asyncio
async def test_the_smoke_check_is_a_call_to_the_capability():
    narrated = [
        {
            "name": "execute_python",
            "input": {"code": "# you now have three capabilities."},
        }
    ]
    called = [_sdk("roots-mlops-capabilities_wx", '{"predictions": ["clear"]}')]

    narrated_score = await _score(_scenario(steps=["smoke_check"]), narrated)
    called_score = await _score(_scenario(steps=["smoke_check"]), [], called)

    assert narrated_score.dimensions["steps_completed"] == 0.0
    assert called_score.dimensions["steps_completed"] == 1.0


# ---------------------------------------------------------------------------
# feature_engineering — the step must gate on a derivation, not on a word
# ---------------------------------------------------------------------------


async def _fe_credited(code: str) -> bool:
    calls = [{"name": "execute_python", "input": {"code": code}}]
    score = await _score(_scenario(steps=["feature_engineering"]), calls)
    return score.dimensions["steps_completed"] == 1.0


@pytest.mark.asyncio
async def test_the_word_feature_alone_does_not_credit_the_derivation():
    """``features = df[cols]`` is what a build that trained straight off raw
    columns writes, so it must not score like one that derived aggregates."""
    assert not await _fe_credited("features = df[['speed', 'heading']]")


@pytest.mark.asyncio
async def test_a_grouped_aggregation_credits_the_derivation():
    assert await _fe_credited(
        "feats = df.groupby('track_id').agg(speed_mean=('speed', 'mean'))"
    )


@pytest.mark.asyncio
async def test_a_row_wise_kinematics_derivation_credits_the_derivation():
    """capability_building.yaml's ``trajectory_prediction`` shape: course and
    speed change over a vessel's last N reports, which is not a groupby."""
    assert await _fe_credited(
        "df['course_delta'] = df['heading'].diff()\n"
        "df['speed_trend'] = df['speed'].rolling(3).mean()"
    )


@pytest.mark.asyncio
async def test_a_fitted_transformer_credits_the_derivation():
    assert await _fe_credited("X = StandardScaler().fit_transform(raw[cols])")


@pytest.mark.asyncio
async def test_a_derivation_in_the_submitted_training_code_counts():
    """The build runs the recipe's training code, so a derivation there is real."""
    submitted = _sdk(
        "entmoot-local_SubmitBuild",
        _status("queued", None, "classification"),
        input={"spec": {"recipe": {"training_code": "df.groupby('track').agg(...)"}}},
    )

    score = await _score(_scenario(steps=["feature_engineering"]), [], [submitted])

    assert score.dimensions["steps_delivered"] == 1.0


# ---------------------------------------------------------------------------
# Reading a playbook is not doing the work
# ---------------------------------------------------------------------------

_SKILLS = Path(__file__).resolve().parents[5] / "src/entmoot/fangorn/entmoot/skills"


def _playbook_markers(text: str) -> list[str]:
    """Steps whose markers the playbook text itself contains."""
    lowered = text.lower()
    return [
        step
        for step, markers in _STEP_MARKERS.items()
        if step != "activate_skill" and any(m in lowered for m in markers)
    ]


@pytest.mark.parametrize("skill", ["automl", "model-building"])
@pytest.mark.asyncio
async def test_reading_a_playbook_credits_none_of_the_steps_it_describes(skill: str):
    """The ``skills`` tool returns SKILL.md verbatim, which names the verbs this
    scorer greps for. Before its output was excluded, an activate-and-narrate run
    scored 5.0 on every `automl.yaml` scenario."""
    text = (_SKILLS / skill / "SKILL.md").read_text()
    described = _playbook_markers(text)
    assert described, (
        f"the {skill} playbook names no step marker, so this test guards nothing — "
        "re-point it at whatever the skills tool now returns"
    )
    calls = [{"name": "skills", "input": {"skill_name": skill}, "output": text}]

    score = await _score(_scenario(steps=described), calls)

    assert score.dimensions["steps_completed"] == 0.0, score.reasoning


@pytest.mark.asyncio
async def test_a_real_build_still_scores_with_the_playbook_in_context():
    text = (_SKILLS / "automl" / "SKILL.md").read_text()
    calls = [
        {"name": "skills", "input": {"skill_name": "automl"}, "output": text},
        *_agent_calls(),
    ]

    score = await _score(_scenario(), calls, _build_calls(_completed()))

    assert score.passed
    assert score.dimensions["steps_completed"] == 10.0

"""Deterministic scorer for capability-build runs (the ``automl`` skill).

Ordinary chat scenarios are graded by an LLM judge on answer quality. A
capability build is different: the deliverable is a registered capability and a
model, not prose, and the agent's report claims success whether or not it is
true. So the score comes from execution evidence, never narration.

A build runs in three places. The chat lead activates the ``automl`` skill and
spawns a ``model-builder`` worker. The worker inspects the data in its own
sandbox and submits one build spec with ``automl.submit``. The platform then
trains, evaluates, deploys and registers the capability with no model call; a
trained model is registered as a candidate, scored on its holdout and
published. The evidence follows that split:

- Steps the agents perform (activation, delegation, discovery, loading,
  inspection, feature derivation, submission, a smoke call) are read from their
  tool calls: the ``execute_python`` code and output on the event stream, and
  the SDK calls in each turn's call log (``EvalResult.sdk_calls``).
- Steps the platform performs (train, test, deploy, register, publish, the
  paired inference script) are read from the build's own result, as
  ``builds.status()`` reported it. Training code inside a submitted spec proves
  nothing ran, so no marker can credit these.

Two anti-narration guarantees:

1. A step counts as delivered only from a call that ran without error. A marker
   in a crashed cell is written code, not a delivered step. Coverage
   (attempted) is still reported for diagnostics; delivery is what gates.
2. Model quality is the holdout metric the build logged and the platform read
   back, not a number in the transcript. Each task type has its own bar:
   classification a 0..1 floor, regression ``r2 >= min_r2`` (default 0, beat
   the mean), anomaly detection a sane flagged-rate band.
"""

from __future__ import annotations

import json
import re
from typing import Any

from packages.tests.eval.harness.results.models import EvalResult, JudgeScore
from packages.tests.eval.harness.scenarios.models import EvalScenario

# Evidence patterns for the steps the agents perform: a step is complete when any
# marker appears in the combined tool-call text. Lowercased substrings, matched
# case-insensitively.
_STEP_MARKERS: dict[str, tuple[str, ...]] = {
    # Activation itself is the evidence; the arg blob may be a repr or JSON.
    "activate_skill": (
        "skill_name': 'automl",
        'skill_name": "automl',
        "skills automl",
    ),
    # The lead hands the build to the model-builder role. ``_call_text`` renders
    # a spawn call as its task roles only, so a free-form worker is not this.
    "delegate": ("role: model-builder",),
    "discover": (
        # Introspection over ``data.sources``, with a ranked ``.search(...)`` fallback.
        "dir(data.sources)",
        "data.sources",
        "workspace.find(",
        "workspace.datasets",
        "list_datasets",
        ".search(",
        "dir(capabilities)",
        "discover",
    ),
    # ``data.query`` belongs to load_data, not here: one call must not credit
    # both steps. Discovery is introspection, not the fetch.
    "load_data": (
        "read_csv",
        "load_data",
        "pd.read",
        "data.query",
        "analytics.sql(",
        "load_dataset",
    ),
    "inspect": (
        ".describe(",
        ".head(",
        ".info(",
        ".dtypes",
        "value_counts",
        "profile",
        "schema",
    ),
    # Evidence of a DERIVATION, not of the word "feature", which every ML build
    # emits: a build that trained straight off raw columns must not score like
    # one that derived track-level aggregates. These require a shape: a grouped
    # aggregation, a row-wise/temporal derivation, a named derivation helper, or
    # a fitted transformer. None of them appears in a raw-column build.
    #
    # The rolling/shift/diff group is not decoration: a per-entity KINEMATICS
    # derivation (capability_building.yaml's ``trajectory_prediction`` — course
    # and speed change over a vessel's last 10 AIS reports) is vectorised column
    # arithmetic over sorted rows, not a groupby.
    "feature_engineering": (
        "groupby(",
        "group_by(",
        ".agg(",
        ".rolling(",
        ".shift(",
        ".diff(",
        "def engineer_features",
        "engineer_features(",
        ".fit_transform(",
        "columntransformer",
        "standardscaler(",
    ),
    # The worker's call, or the platform's record of it.
    "submit": ("automl.submit(", "entmoot-local_submitbuild"),
    # The lead calls the registered capability. ``roots-mlops-capabilities_`` is the
    # qualified prefix such a call logs; bare ``capabilities.`` lands in prose
    # ("you now have three capabilities.").
    "smoke_check": ("roots-mlops-capabilities_",),
    # Stateless/compute builds (no_training): the model-builder designs a scoring
    # function and the build ships it as code.
    "design_function": ("def ", "scoring function", "lambda", "implement", "compute"),
}

# Steps the platform performs, in the order it runs them, keyed by the stage a
# failed build reports. A build that failed at a stage delivered the ones before
# it. A compute build trains nothing, so it has no train, test or publish step.
# Publish follows a candidate registration: roots scores the endpoint on the
# holdout and makes it the version that serves.
_BUILD_STAGES: tuple[tuple[str, frozenset[str]], ...] = (
    ("train", frozenset({"train"})),
    ("evaluate", frozenset({"test"})),
    ("deploy", frozenset({"deploy", "deploy_code"})),
    ("register", frozenset({"register"})),
    ("publish", frozenset({"publish"})),
)
_TRAINED_ONLY_STEPS = frozenset({"train", "test", "publish"})
# The build saves the paired inference script once it has registered.
_BUILD_STEPS = (
    "train",
    "test",
    "deploy",
    "deploy_code",
    "register",
    "publish",
    "inference_script",
)

_SUBMIT_TOOL = "entmoot-local_submitbuild"
_STATUS_TOOL = "entmoot-local_getbuildstatus"
_FINISHED_STATUSES = frozenset({"completed", "failed", "cancelled"})
# Read field by field rather than as one JSON document: the call log cuts a
# result at 2,000 characters, which can drop the end of a failed build's log
# tail, and every field read here comes before it.
_BUILD_FIELD_RE = {
    key: re.compile(
        rf'"{key}"\s*:\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|null)'
    )
    for key in (
        "status",
        "outcome",
        "stage",
        "task_type",
        "primary_metric",
        "metric_value",
        "published_via",
        "inference_script_id",
        "inference_script_error",
    )
}

# Delivery steps a build must hit to have produced a usable capability, chosen
# per task type by ``_critical_steps``.
_CRITICAL_ML = frozenset({"train", "deploy", "register"})
_CRITICAL_COMPUTE = frozenset({"deploy_code", "register"})
# Tasks solvable either by fitting a model or by deploying computed constants as
# code. The model-building skill names anomaly scoring as this case, so requiring
# ``train`` would fail a build for following it.
_CRITICAL_EITHER_PATH = frozenset({"deploy", "register"})


def _critical_steps(ground_truth: dict[str, Any]) -> frozenset[str]:
    """Delivery steps required to have produced a usable capability.

    Three shapes: a fitted model must train, a stateless capability must ship
    code, and a task where either is correct must only deploy and register.
    """
    if ground_truth.get("no_training") or ground_truth.get("task_type") == "compute":
        return _CRITICAL_COMPUTE
    if ground_truth.get("training_optional"):
        return _CRITICAL_EITHER_PATH
    return _CRITICAL_ML


def _build_fields(call: dict[str, Any]) -> dict[str, Any]:
    """The build-status fields in one submit or status call's result."""
    output = call.get("output")
    text = output if isinstance(output, str) else json.dumps(output, default=str)
    fields: dict[str, Any] = {}
    for key, pattern in _BUILD_FIELD_RE.items():
        match = pattern.search(text)
        if not match:
            continue
        try:
            fields[key] = json.loads(match.group(1))
        except ValueError:
            continue
    return fields


def _build_steps(
    sdk_calls: list[dict[str, Any]],
) -> tuple[set[str], set[str], dict[str, Any] | None]:
    """The steps the platform ran for this run's build.

    Returns:
        The build steps attempted and delivered, and the fields of the last
        status that reported the build finished, or None when none did.
    """
    submitted: dict[str, Any] | None = None
    finished: dict[str, Any] | None = None
    for call in sdk_calls:
        # A failed build's status may carry a traceback in its log tail, so only
        # the call's own error flag disqualifies it.
        if call.get("is_error"):
            continue
        name = str(call.get("name", "")).lower()
        if name == _SUBMIT_TOOL:
            submitted = _build_fields(call)
        elif name == _STATUS_TOOL:
            fields = _build_fields(call)
            if fields.get("status") in _FINISHED_STATUSES:
                finished = fields
    if submitted is None and finished is None:
        return set(), set(), None

    task_type = (finished or {}).get("task_type") or (submitted or {}).get("task_type")
    stages = [
        (stage, steps - _TRAINED_ONLY_STEPS if task_type == "compute" else steps)
        for stage, steps in _BUILD_STAGES
    ]
    attempted = {step for _, steps in stages for step in steps}
    delivered: set[str] = set()
    if finished is None:
        return attempted, delivered, None

    finished = {**finished, "task_type": task_type}
    if finished.get("outcome") == "completed":
        # A model registered directly was never published as a candidate.
        if finished.get("published_via") != "candidate":
            attempted.discard("publish")
        delivered = set(attempted)
    else:
        # A build cancelled before it started, or stopped at a stage this scorer
        # does not know, delivered nothing.
        ran: set[str] = set()
        for stage, steps in stages:
            if stage == finished.get("stage"):
                # This stage ran and failed; the later ones never ran.
                attempted = ran | steps
                delivered = set(ran)
                break
            ran |= steps
    if finished.get("inference_script_id") or finished.get("inference_script_error"):
        attempted.add("inference_script")
    if finished.get("inference_script_id"):
        delivered.add("inference_script")
    return attempted, delivered, finished


# Default anomaly flagged-rate band — flagging ~nothing or ~everything is
# useless whatever the internal metric. Overridable per scenario.
_DEFAULT_ANOMALY_BAND = (0.005, 0.25)


def _quality_gate(
    ground_truth: dict[str, Any], build: dict[str, Any] | None
) -> tuple[bool, float, str]:
    """Whether the build met its MODEL-QUALITY bar, by task type.

    Returns ``(meets, graded_value, reason)``, graded on the holdout metric the
    finished build reported.

    - classification/default: ``value >= min_accuracy`` (min_accuracy may name
      any 0..1 metric the build measured: accuracy, balanced_accuracy or
      f1_macro). No floor → vacuously met, but a scenario SHOULD set one.
    - regression: ``r2 >= min_r2`` (default 0.0 — must beat predicting the mean).
    - anomaly_detection: the flagged rate must sit in a sane band.
    - compute (no_training): no model to measure → vacuously met. So is a build
      the platform shipped as code where the task allowed it, since the
      platform measures no metric for one.
    """
    task = ground_truth.get("task_type", "")
    if ground_truth.get("no_training") or task == "compute":
        return True, 0.0, "compute build — no model-quality gate"
    if build is None or build.get("outcome") != "completed":
        return False, 0.0, "no completed build reported a holdout metric"
    if build.get("task_type") == "compute":
        return True, 0.0, "the build shipped code, which reports no metric"

    metric = build.get("primary_metric")
    value = build.get("metric_value")
    if not isinstance(value, (int, float)):
        return False, 0.0, f"the build reported no value for {metric}"
    value = float(value)

    if task == "regression":
        min_r2 = float(ground_truth.get("min_r2", 0.0))
        if metric != "r2":
            return False, value, f"a regression build reported {metric}, not r2"
        ok = value >= min_r2
        return ok, value, f"regression r2={value:.3f} vs min_r2={min_r2}"

    if task == "anomaly_detection":
        lo = float(ground_truth.get("min_anomaly_rate", _DEFAULT_ANOMALY_BAND[0]))
        hi = float(ground_truth.get("max_anomaly_rate", _DEFAULT_ANOMALY_BAND[1]))
        if metric != "anomaly_rate":
            return False, value, f"an anomaly build reported {metric}, not a rate"
        ok = lo <= value <= hi
        return ok, value, f"anomaly flagged-rate={value} vs band [{lo}, {hi}]"

    min_acc = ground_truth.get("min_accuracy")
    if min_acc is None:
        return True, value, f"no min_accuracy floor; {metric}={value:.3f}"
    ok = value >= float(min_acc)
    return ok, value, f"{metric}={value:.3f} vs min={min_acc}"


# Tools whose output is prose. ``skills`` returns a playbook that names every
# verb this scorer greps for, so a build could score by reading instructions.
# Its input is kept: that is how activation is detected.
_PROSE_OUTPUT_TOOLS = frozenset({"skills"})

_INPUT_KEYS = ("input", "arguments", "tool_args")
_OUTPUT_KEYS = ("output", "result")


def _spawn_roles(call: dict[str, Any]) -> list[str]:
    """The roles a ``spawn`` call asked for."""
    for key in _INPUT_KEYS:
        value = call.get(key)
        if isinstance(value, dict) and isinstance(value.get("tasks"), list):
            return [
                str(task.get("role", ""))
                for task in value["tasks"]
                if isinstance(task, dict)
            ]
    return []


def _call_text(call: dict[str, Any]) -> str:
    """One call flattened to lowercase text for marker matching."""
    name = str(call.get("name", ""))
    if name == "spawn":
        # Who the lead delegated to is the evidence. A task's goal is the lead's
        # prose, and the result is each worker's summary of itself.
        roles = (f"role: {role}" for role in _spawn_roles(call))
        return " ".join([name, *roles]).lower()
    keys = _INPUT_KEYS
    if name not in _PROSE_OUTPUT_TOOLS:
        keys = (*_INPUT_KEYS, *_OUTPUT_KEYS)
    parts = [name]
    for key in keys:
        v = call.get(key)
        if v is not None:
            parts.append(str(v))
    return " ".join(parts).lower()


# Text that means a call ran but did not complete — an interpreter traceback, an
# SDK invoker error wrapper, or a timeout.
_FAILURE_SIGNATURES = (
    "traceback (most recent call last)",
    "sdk tool error",
    "sdk tool failed",
    "execution timed out",
    # execute_python timeout outcomes (entmoot/infrastructure/sandbox/tool.py):
    # the cell was stopped, is still running, or was never started.
    "cell stopped after",
    "still running in the background",
    "this cell was not started",
)
# Result-payload ``status`` values that mean the underlying call errored
# (see runner._parse_tool_result / the live-runner status vocabulary).
_FAILURE_STATUSES = frozenset({"error", "failed", "failure", "timeout", "cancelled"})


def _call_failed(call: dict[str, Any]) -> bool:
    """Whether this tool call errored — so its markers must not count as delivered.

    A step marker (``automl.submit(``, ``.describe(``, …) that appears in a cell
    that then raised is *written code*, not a completed step. Crediting it would
    reintroduce the lie the deterministic scorer exists to avoid: the agent's
    prose claims success either way. Reads the explicit error flag, the result
    ``status``, and known failure signatures in the output text.
    """
    if call.get("is_error") is True:
        return True
    if str(call.get("status", "")).strip().lower() in _FAILURE_STATUSES:
        return True
    for key in ("output", "result"):
        v = call.get(key)
        if v is not None and any(sig in str(v).lower() for sig in _FAILURE_SIGNATURES):
            return True
    return False


class AutomlScorer:
    """Deterministic step-completion + model-quality scorer for capability builds."""

    name = "automl"

    async def score(self, scenario: EvalScenario, result: EvalResult) -> JudgeScore:
        sdk_calls = result.sdk_calls or []
        calls = [*(result.tool_calls or []), *sdk_calls]
        # Coverage counts what the build attempted; delivery gates on the
        # success view, so a crashed call is never credited.
        blob = "\n".join(_call_text(c) for c in calls)
        ok_blob = "\n".join(_call_text(c) for c in calls if not _call_failed(c))
        build_attempted, build_delivered, build = _build_steps(sdk_calls)

        def evidenced(step: str, text: str, build_steps: set[str]) -> bool:
            if step in _BUILD_STEPS:
                return step in build_steps
            return any(m in text for m in _STEP_MARKERS.get(step, ()))

        expected = list(
            scenario.ground_truth.get("expected_steps")
            or [*_STEP_MARKERS, *_BUILD_STEPS]
        )
        detected = {s for s in expected if evidenced(s, blob, build_attempted)}
        delivered = {s for s in expected if evidenced(s, ok_blob, build_delivered)}
        step_fraction = len(detected) / len(expected) if expected else 0.0

        critical = _critical_steps(scenario.ground_truth) & set(expected)
        critical_done = critical.issubset(delivered)

        meets_quality, graded_value, quality_reason = _quality_gate(
            scenario.ground_truth, build
        )

        # Blend step coverage with the quality gate, mapped to 1..5. Missing a
        # critical step or the quality bar caps the score below passing.
        quality_component = 1.0 if meets_quality else 0.0
        norm = 0.6 * step_fraction + 0.4 * quality_component
        overall = round(1.0 + 4.0 * norm, 1)
        if not critical_done or not meets_quality:
            overall = min(overall, 2.5)  # below the 3.0 pass line

        missing = [s for s in expected if s not in detected]
        # Attempted but not delivered: a failed call, or a build that stopped.
        crashed = sorted(detected - delivered)
        reasoning = (
            f"steps {len(detected)}/{len(expected)} "
            f"(missing: {missing or 'none'}"
            f"{f'; crashed: {crashed}' if crashed else ''}); "
            f"critical {'ok' if critical_done else 'INCOMPLETE'}; "
            f"quality {'MET' if meets_quality else 'BELOW'}: {quality_reason}"
            f"{'' if build else ' [no finished build was reported]'}"
        )

        return JudgeScore(
            judge_name=self.name,
            dimensions={
                "steps_completed": float(len(detected)),
                "steps_delivered": float(len(delivered)),
                "steps_expected": float(len(expected)),
                "step_fraction": round(step_fraction, 3),
                "graded_metric": round(graded_value, 4),
                "meets_quality_bar": 1.0 if meets_quality else 0.0,
                "has_build_result": 1.0 if build else 0.0,
                "critical_steps_complete": 1.0 if critical_done else 0.0,
            },
            overall=overall,
            reasoning=reasoning,
            passed=overall >= 3.0,
        )

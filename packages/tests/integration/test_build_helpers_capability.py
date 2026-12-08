"""Static guards for the capability-build helper.

Pure unit tests — no cluster, no network.

The timing-chain tests pin the one invariant that nothing at runtime enforces
and that a single wrong number silently defeats:

    poll budget  <  pytest timeout  <  CI job timeout

If the poll budget exceeds the pytest timeout, ``submit_capability_build``'s
diagnostic assertion never runs. If the pytest timeout meets or exceeds the
GitLab job wall (``.review-verify: timeout: 45 minutes``, which the
capabilities/llm/mlops scale leg inherits with no override), the runner kills
the job before pytest fires: no diagnostic, and the ``scale_build`` fixture's
``finally`` teardown is skipped, leaking a predictor pod + minted workspace
into the shared ``fangorn-mlops`` namespace.

The parsing tests cover how the helper reads a build out of a turn: the build
runs in a spawned worker whose calls only reach the terminal event's call log,
and those helpers otherwise run only against a live cluster. The
``unit-tests:integration-static`` job runs ``pytest packages/tests/integration/
-m static`` on every MR, and ``make unit`` runs the same invocation.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from build_helpers_capability import (
    BUILD_POLL_MAX_ITERATIONS,
    POLL_INTERVAL_S,
    REVIEW_VERIFY_JOB_TIMEOUT_S,
    SCALE_PYTEST_TIMEOUT_S,
    TURN_POLL_MAX_ITERATIONS,
    model_builder_tasks,
    submitted_build_id,
    submitted_spec,
)

pytestmark = pytest.mark.static

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCALE_TEST = (
    _REPO_ROOT
    / "packages"
    / "tests"
    / "integration"
    / "capabilities"
    / "mlops"
    / "test_capability_build_scale.py"
)

# Headroom each gap must cover (see the timing-chain comment in
# build_helpers_capability). The poll→pytest gap absorbs the post-poll event fetch +
# teardown + assertions; the pytest→job gap absorbs runner setup before pytest
# starts (image pull, uv sync, kubeconfig, collection).
_MIN_POLL_TO_PYTEST_GAP_S = 180
_MIN_PYTEST_TO_JOB_GAP_S = 300


class TestScaleTimingChain:
    def test_poll_budget_below_pytest_timeout(self) -> None:
        # The turn and then the build each poll up to their ceiling.
        poll_budget_s = (
            TURN_POLL_MAX_ITERATIONS + BUILD_POLL_MAX_ITERATIONS
        ) * POLL_INTERVAL_S
        assert poll_budget_s + _MIN_POLL_TO_PYTEST_GAP_S <= SCALE_PYTEST_TIMEOUT_S, (
            f"scale poll budget {poll_budget_s}s leaves under "
            f"{_MIN_POLL_TO_PYTEST_GAP_S}s before the {SCALE_PYTEST_TIMEOUT_S}s "
            f"pytest timeout — the diagnostic assertion may never run and "
            f"teardown may be cut off. Lower TURN_POLL_MAX_ITERATIONS or "
            f"BUILD_POLL_MAX_ITERATIONS, or raise SCALE_PYTEST_TIMEOUT_S."
        )

    def test_pytest_timeout_below_job_timeout(self) -> None:
        assert (
            SCALE_PYTEST_TIMEOUT_S + _MIN_PYTEST_TO_JOB_GAP_S
            <= REVIEW_VERIFY_JOB_TIMEOUT_S
        ), (
            f"pytest timeout {SCALE_PYTEST_TIMEOUT_S}s leaves under "
            f"{_MIN_PYTEST_TO_JOB_GAP_S}s before the "
            f"{REVIEW_VERIFY_JOB_TIMEOUT_S}s job wall — the runner kills the job "
            f"before pytest fires (no diagnostic, teardown skipped, resources "
            f"leaked). Lower SCALE_PYTEST_TIMEOUT_S."
        )

    def test_scale_module_wires_the_named_constant(self) -> None:
        """A future edit that re-hardcodes the timeout would pass the numeric
        checks above while detaching the scale test from them. Pin that the
        scale module actually consumes the shared constant."""
        source = _SCALE_TEST.read_text()
        assert "pytest.mark.timeout(SCALE_PYTEST_TIMEOUT_S)" in source, (
            "test_capability_build_scale must set its timeout from "
            "SCALE_PYTEST_TIMEOUT_S, not a hardcoded literal"
        )


def _submit_record(result: str, spec: dict) -> dict:
    return {
        "tool_name": "entmoot-local_SubmitBuild",
        "arguments": {"spec": spec},
        "result": result,
        "is_error": False,
    }


class TestReadingTheBuild:
    def test_only_the_leads_model_builder_tasks_count(self) -> None:
        events = [
            {
                "type": "tool_call",
                "tool_name": "spawn",
                "tool_args": {
                    "tasks": [
                        {"role": "model-builder", "goal": "build it"},
                        {"role": "researcher", "goal": "look around"},
                    ]
                },
            },
            # A worker's own spawn-shaped call is not the lead delegating.
            {
                "type": "tool_call",
                "tool_name": "spawn",
                "source_id": "researcher#1",
                "tool_args": {"tasks": [{"role": "model-builder", "goal": "x"}]},
            },
        ]

        assert model_builder_tasks(events) == [
            {"role": "model-builder", "goal": "build it"}
        ]

    def test_the_build_id_survives_a_result_cut_off_mid_json(self) -> None:
        whole = json.dumps({"build_id": "b-42", "status": "queued", "spec": {}})

        assert submitted_build_id(_submit_record(whole, {})) == "b-42"
        assert submitted_build_id(_submit_record(whole[:40], {})) == "b-42"

    def test_the_echoed_spec_overrides_elided_arguments(self) -> None:
        echoed = {"capability_name": "weather", "task_type": "classification"}
        submitted = {
            "capability_name": "<12 chars elided>",
            "recipe": {"training_code": "<4000 chars elided>"},
        }
        record = _submit_record(
            json.dumps({"build_id": "b-1", "spec": echoed}), submitted
        )

        assert submitted_spec(record) == {
            "capability_name": "weather",
            "task_type": "classification",
            "recipe": {"training_code": "<4000 chars elided>"},
        }

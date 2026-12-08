"""Tests for MLNamespace — ML SDK with train."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolError
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import (
    MLNamespace,
    TrainingJobFailed,
    TrainingRegisteredNoModel,
    TrainingStopped,
)

_SUBMITTED = '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
_WAITING = (
    '{"job_id": "j1", "status": "Pending", '
    '"pending_reason": "Unschedulable: 0/1 nodes are available"}\n'
)


@pytest.fixture()
def invoker():
    mock = MagicMock()
    mock.invoke = MagicMock(
        return_value={
            "text": '{"job_id": "j1", "endpoint_name": "mlops-serve-test", '
            '"status": "Submitted"}\n\n# OK'
        }
    )
    mock.coerce_ref = MagicMock(side_effect=lambda v: v)
    return mock


@pytest.fixture()
def ml(invoker):
    return MLNamespace(invoker)


class TestTrainSubmitArgs:
    """Argument wiring for the Train tool call.

    These use ``background=True`` so train() returns immediately after
    submission (no polling), letting us inspect the submit args directly.
    """

    def test_calls_correct_tool(self, invoker, ml):
        ml.train(
            code="x", capability_name="classify_x", dataset_id="ds-1", background=True
        )
        call = invoker.invoke.call_args
        assert call[0][0] == "roots-mlops-training_Train"
        args = call[0][1]
        assert args["code"] == "x"
        assert args["capability_name"] == "classify_x"
        assert args["framework"] == "sklearn"

    def test_passes_framework(self, invoker, ml):
        ml.train(code="x", capability_name="n", framework="pytorch", background=True)
        args = invoker.invoke.call_args[0][1]
        assert args["framework"] == "pytorch"

    def test_coerces_dataset_ref(self, invoker, ml):
        ref = {"id": "ds-2", "table_name": "t"}
        ml.train(code="x", capability_name="n", dataset_id=ref, background=True)
        invoker.coerce_ref.assert_called_once_with(ref)

    def test_capability_name_is_required(self, invoker, ml):
        with pytest.raises(TypeError):
            ml.train(code="x")  # type: ignore[call-arg]

    def test_never_forwards_callback_args(self, invoker, ml):
        """The async callback handoff is gone — Train carries no callback."""
        ml.train(code="x", capability_name="c", background=True)
        args = invoker.invoke.call_args[0][1]
        assert "callback_url" not in args
        assert "callback_token" not in args


class TestJobStatus:
    def test_polls_correct_tool(self, invoker, ml):
        invoker.invoke.return_value = {
            "text": '{"job_id": "j1", "status": "Running"}\n'
        }
        result = ml.job_status(job_id="j1")
        assert result["status"] == "Running"
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_GetTrainingJobStatus", {"job_id": "j1"}
        )


class TestBackgroundTrain:
    """background=True submits and returns the job_id immediately (no poll).

    For long jobs where blocking the agent session would be wasteful — the
    agent does other work and polls ml.job_status(job_id) on its own cadence.
    """

    def test_returns_running_handle_without_polling(self, invoker, ml):
        invoker.invoke.return_value = {
            "text": '{"job_id": "j1", "capability_name": "classify_x", '
            '"model_name": "ws__classify_x", "status": "submitted"}\n'
        }
        result = ml.train(
            code="x",
            capability_name="classify_x",
            dataset_id="ds-1",
            background=True,
        )
        assert result["status"] == "running"
        assert result["job_id"] == "j1"
        assert result["capability_name"] == "classify_x"
        assert result["model_name"] == "ws__classify_x"
        # Only the submit call — no GetTrainingJobStatus polling.
        invoker.invoke.assert_called_once()
        assert invoker.invoke.call_args[0][0] == "roots-mlops-training_Train"

    def test_wait_and_background_are_mutually_exclusive(self, invoker, ml):
        with pytest.raises(ValueError, match="either wait=True or background=True"):
            ml.train(code="x", capability_name="c", wait=True, background=True)

    def test_background_overrides_the_inline_wait(self, invoker):
        """Even though train() polls inline by default (the
        common config), background=True must NOT poll — the opt-in async
        handoff has to win over the namespace default."""
        ml = MLNamespace(invoker, poll_interval_s=0.0)
        invoker.invoke.return_value = {
            "text": '{"job_id": "bg1", "model_name": "m", "status": "submitted"}\n'
        }
        result = ml.train(code="x", capability_name="c", background=True)
        assert result["status"] == "running"
        invoker.invoke.assert_called_once()  # submit only, no poll

    def test_wait_false_is_also_background(self, invoker):
        """wait=False is the explicit spelling of background — it must return
        the running handle without polling, regardless of the default."""
        ml = MLNamespace(invoker, poll_interval_s=0.0)
        invoker.invoke.return_value = {
            "text": '{"job_id": "bg2", "model_name": "m", "status": "submitted"}\n'
        }
        result = ml.train(code="x", capability_name="c", wait=False)
        assert result["status"] == "running"
        assert result["job_id"] == "bg2"
        invoker.invoke.assert_called_once()

    def test_handoff_then_reentrant_poll_to_completion(self, invoker, ml):
        """The full async handoff: submit in background, then the agent drives
        completion itself via ml.job_status(job_id) on its own cadence. This
        is the path a long (hours) training job takes."""
        invoker.invoke.side_effect = [
            {
                "text": '{"job_id": "j9", "model_name": "ws__c", "status": "submitted"}\n'
            },
            {"text": '{"job_id": "j9", "status": "Running"}\n'},
            {"text": '{"job_id": "j9", "status": "Running"}\n'},
            {
                "text": '{"job_id": "j9", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
            },
        ]
        handle = ml.train(code="x", capability_name="c", background=True)
        assert handle["status"] == "running"
        job_id = handle["job_id"]

        # Agent polls on its own schedule until terminal.
        statuses = [
            ml.job_status(job_id)["status"],
            ml.job_status(job_id)["status"],
            ml.job_status(job_id)["status"],
        ]
        assert statuses == ["Running", "Running", "Succeeded"]
        # Each job_status hit the status tool with the handed-back job_id.
        for call in invoker.invoke.call_args_list[1:]:
            assert call[0][0] == "roots-mlops-training_GetTrainingJobStatus"
            assert call[0][1] == {"job_id": "j9"}

    def test_background_does_not_trip_circuit_breaker(self, invoker):
        """Background submits return before the outcome is known, so they must
        not touch the consecutive-failure counter — a fire-and-forget job that
        later fails is the agent's responsibility to detect via job_status,
        and shouldn't wedge the breaker for a subsequent wait-mode train."""
        ml = MLNamespace(invoker, poll_interval_s=0.0)
        invoker.invoke.return_value = {
            "text": '{"job_id": "bg3", "model_name": "m", "status": "submitted"}\n'
        }
        for _ in range(5):
            ml.train(code="x", capability_name="c", background=True)
        assert ml._consecutive_failures == 0

    def test_background_missing_job_id_returns_empty_handle(self, invoker, ml):
        """A malformed submission (no job_id) in background mode returns a
        handle with empty fields rather than raising — the agent can detect
        the empty job_id and react, vs. wait-mode which raises because it
        can't poll. Robustness: never crash the agent on a degraded submit."""
        invoker.invoke.return_value = {"text": '{"status": "submitted"}\n'}
        result = ml.train(code="x", capability_name="c", background=True)
        assert result["status"] == "running"
        assert result["job_id"] == ""
        assert result["capability_name"] == "c"  # falls back to the arg


class TestSyncTrainAwaitCompletion:
    """Default train() polls the K8s Job to completion and returns the result.

    This is the common case (train() polls inline by default): the agent
    blocks on the job like a notebook cell, then continues with the model_uri.
    """

    @pytest.fixture()
    def ml_await(self, invoker):
        # Default await mode, but no real sleeping in tests.
        return MLNamespace(invoker, poll_interval_s=0.0)

    def test_default_train_polls_to_completion(self, invoker, ml_await):
        """With no wait/background flag, train() blocks until terminal."""
        submission = {
            "text": '{"job_id": "j1", "capability_name": "c", '
            '"model_name": "ws__c", "status": "submitted"}\n'
        }
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
        }
        invoker.invoke.side_effect = [submission, success]

        result = ml_await.train(code="x", capability_name="c", dataset_id="ds-1")

        assert result["status"] == "completed"
        # 1 submit + 1 status poll
        assert invoker.invoke.call_count == 2

    def test_returns_full_result_on_success(self, invoker, ml_await):
        submission = {
            "text": '{"job_id": "j1", "capability_name": "classify_x", '
            '"model_name": "ws-A__classify_x", "status": "submitted", '
            '"dataset": {"id": "ds-1", "manifest_sha256": "9c"}}\n'
        }
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", '
            '"model_uri": "models:/ws-A__classify_x/4", "model_version": "4", '
            '"run_id": "run-4", "training_image": '
            '{"image": "train:dev", "image_id": "sha256:1f"}, '
            '"holdout": {"location": "s3://b/h.parquet", "bytes": 8}, '
            '"environment": {"release": "r1", "python_version": "3.12", '
            '"sklearn_version": "1.5", "packages_sha256": "ab"}}\n'
        }
        invoker.invoke.side_effect = [submission, success]
        result = ml_await.train(
            code="x", capability_name="classify_x", dataset_id="ds-1"
        )
        assert result["status"] == "completed"
        assert result["capability_name"] == "classify_x"
        assert result["model_name"] == "ws-A__classify_x"
        # The exact version the job registered, so deploy never picks "latest".
        assert result["model_uri"] == "models:/ws-A__classify_x/4"
        assert result["model_version"] == "4"
        assert result["run_id"] == "run-4"
        assert result["framework"] == "sklearn"
        assert result["job_id"] == "j1"
        # What the job read and the image it ran in, for the version's record.
        assert result["dataset"] == {"id": "ds-1", "manifest_sha256": "9c"}
        assert result["training_image"] == {
            "image": "train:dev",
            "image_id": "sha256:1f",
        }
        assert result["holdout"] == {"location": "s3://b/h.parquet", "bytes": 8}
        assert result["environment"] == {
            "release": "r1",
            "python_version": "3.12",
            "sklearn_version": "1.5",
            "packages_sha256": "ab",
        }
        assert "training_image_error" not in result
        assert "holdout_error" not in result
        assert "environment_error" not in result

    def test_says_why_the_training_image_or_holdout_is_unknown(self, invoker, ml_await):
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", '
            '"model_uri": "models:/m/1", "training_image_error": "pod gone", '
            '"holdout_error": "wrote no holdout", '
            '"environment_error": "Could not read run r"}\n'
        }
        invoker.invoke.side_effect = [submission, success]

        result = ml_await.train(code="x", capability_name="c", dataset_id="ds-1")

        assert result["training_image"] is None
        assert result["training_image_error"] == "pod gone"
        assert result["holdout"] is None
        assert result["holdout_error"] == "wrote no holdout"
        assert result["environment"] is None
        assert result["environment_error"] == "Could not read run r"

    def test_a_job_that_registered_no_model_fails(self, invoker, ml_await):
        """Exit 0 without a registered version is the training code's failure."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", '
            '"model_error": "none of its MLflow runs registered a version"}\n'
        }
        invoker.invoke.side_effect = [submission, success]
        with pytest.raises(TrainingRegisteredNoModel, match="registered a version"):
            ml_await.train(code="x", capability_name="c", dataset_id="ds-1")

    def test_polls_until_terminal(self, invoker, ml_await):
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
        }
        invoker.invoke.side_effect = [submission, running, running, success]

        result = ml_await.train(code="x", capability_name="c")

        assert result["status"] == "completed"
        # 1 submit + 3 status polls
        assert invoker.invoke.call_count == 4

    def test_failed_job_raises(self, invoker, ml_await):
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        failed = {
            "text": '{"job_id": "j1", "status": "Failed", "error": "OOMKilled", '
            '"log_tail": "Traceback"}\n'
        }
        invoker.invoke.side_effect = [submission, failed]

        with pytest.raises(TrainingJobFailed, match="OOMKilled") as raised:
            ml_await.train(code="x", capability_name="c")
        assert raised.value.log_tail == "Traceback"

    def test_should_stop_cancels_the_job(self, invoker):
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        invoker.invoke.side_effect = [submission, running, {"text": "cancelled"}]
        ml = MLNamespace(invoker, poll_interval_s=0.0, should_stop=lambda: True)

        with pytest.raises(TrainingStopped):
            ml.train(code="x", capability_name="c")
        invoker.invoke.assert_called_with(
            "roots-mlops-training_CancelTrainingJob", {"job_id": "j1"}
        )

    def test_timeout_raises(self, invoker):
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        # Always running → never terminal. Zero timeout forces the
        # deadline to pass on the first loop check.
        invoker.invoke.side_effect = [submission] + [running] * 50
        ml = MLNamespace(
            invoker,
            poll_interval_s=0.0,
            poll_timeout_s=0.0,
        )
        with pytest.raises(RuntimeError, match="did not finish"):
            ml.train(code="x", capability_name="c")

    def test_missing_job_id_raises(self, invoker, ml_await):
        # Submission without a job_id can't be polled.
        invoker.invoke.return_value = {"text": '{"status": "submitted"}\n'}
        with pytest.raises(RuntimeError, match="job_id"):
            ml_await.train(code="x", capability_name="c")


class TestPatienceBudget:
    """``max_wait_s`` lets a worker poll a job up to a budget and then hand
    back a running handle (job_id) instead of blocking on a long train.
    """

    def test_still_running_at_budget_returns_running_handle(self, invoker):
        """Job never terminal + zero budget → running handle, not an error."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        invoker.invoke.side_effect = [submission] + [running] * 10
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        result = ml.train(code="x", capability_name="c", max_wait_s=0.0)

        assert result["status"] == "running"
        assert result["job_id"] == "j1"
        assert result["model_name"] == "m"
        assert result["framework"] == "sklearn"

    def test_completes_within_budget_returns_full_result(self, invoker):
        """A job that finishes before the budget elapses returns completed."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
        }
        invoker.invoke.side_effect = [submission, success]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        result = ml.train(code="x", capability_name="c", max_wait_s=600.0)

        assert result["status"] == "completed"
        assert result["model_uri"] == "models:/m/1"

    def test_patience_exceeded_does_not_trip_circuit_breaker(self, invoker):
        """Yielding a still-running job is not a failure — the breaker that
        trips on consecutive *failures* must stay at zero."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        invoker.invoke.side_effect = [submission] + [running] * 10
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        ml.train(code="x", capability_name="c", max_wait_s=0.0)

        assert ml._consecutive_failures == 0

    def test_no_budget_keeps_hard_timeout_raise(self, invoker):
        """Without max_wait_s the hard poll timeout still raises (unchanged)."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        invoker.invoke.side_effect = [submission] + [running] * 50
        ml = MLNamespace(invoker, poll_interval_s=0.0, poll_timeout_s=0.0)
        with pytest.raises(RuntimeError, match="did not finish"):
            ml.train(code="x", capability_name="c")

    def test_failure_within_budget_still_raises(self, invoker):
        """A genuinely failed job under a budget is still an error, not a
        running handle."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        failed = {"text": '{"job_id": "j1", "status": "Failed", "error": "OOM"}\n'}
        invoker.invoke.side_effect = [submission, failed]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        with pytest.raises(RuntimeError, match="OOM"):
            ml.train(code="x", capability_name="c", max_wait_s=600.0)

    def test_operator_default_budget_applies_without_explicit_arg(self, invoker):
        """An operator-set default_max_wait_s caps inline wait for every train,
        even when the agent didn't pass max_wait_s — so a deployment can force
        long jobs onto the suspend path regardless of agent behaviour."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        invoker.invoke.side_effect = [submission] + [running] * 10
        ml = MLNamespace(
            invoker,
            poll_interval_s=0.0,
            default_max_wait_s=0.0,
        )

        result = ml.train(code="x", capability_name="c")  # no max_wait_s passed

        assert result["status"] == "running"
        assert result["job_id"] == "j1"

    def test_explicit_budget_overrides_operator_default(self, invoker):
        """An explicit max_wait_s wins over the operator default."""
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
        }
        invoker.invoke.side_effect = [submission, success]
        ml = MLNamespace(
            invoker,
            poll_interval_s=0.0,
            default_max_wait_s=0.0,  # would trip immediately...
        )

        # ...but an explicit generous budget lets the quick job complete.
        result = ml.train(code="x", capability_name="c", max_wait_s=600.0)
        assert result["status"] == "completed"


class TestAJobWhosePodHasNotStarted:
    """A pod waiting for room on the cluster, and the mlops-reaper deleting its
    Job once it has waited too long."""

    def test_a_running_handle_says_why_the_pod_has_not_started(self, invoker):
        invoker.invoke.side_effect = [{"text": _SUBMITTED}] + [{"text": _WAITING}] * 5
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        result = ml.train(code="x", capability_name="c", max_wait_s=0.0)

        assert result["status"] == "running"
        assert result["pending_reason"] == "Unschedulable: 0/1 nodes are available"

    def test_a_job_deleted_before_its_pod_started_failed_without_running(self, invoker):
        deleted = SDKToolError(
            "Training job 'j1' does not exist.", error_code="TRAINING_JOB_NOT_FOUND"
        )
        invoker.invoke.side_effect = [{"text": _SUBMITTED}, {"text": _WAITING}, deleted]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        with pytest.raises(TrainingJobFailed) as raised:
            ml.train(code="x", capability_name="c")

        assert raised.value.log_tail is None
        assert "Unschedulable: 0/1 nodes are available" in raised.value.error

    def test_a_status_that_cannot_be_read_is_raised_as_is(self, invoker):
        unreadable = SDKToolError(
            "Could not read training job 'j1'", error_code="INVOCATION_ERROR"
        )
        invoker.invoke.side_effect = [{"text": _SUBMITTED}, unreadable]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        with pytest.raises(SDKToolError) as raised:
            ml.train(code="x", capability_name="c")

        assert raised.value is unreadable


class TestPollRamp:
    """The poll loop checks first, then ramps short→steady between polls so a
    fast job is caught without a wasted leading sleep and a long job isn't
    hammered.
    """

    def test_first_poll_has_no_leading_sleep(self, invoker):
        """A job already terminal on the first status check costs zero sleeps."""
        ml = MLNamespace(invoker, poll_interval_s=15.0)
        invoker.invoke.side_effect = [
            {"text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'},
            {
                "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
            },
        ]
        sleeps: list[float] = []
        with patch(
            "fangorn.entmoot.infrastructure.sandbox.sdk.mlops.time.sleep", sleeps.append
        ):
            result = ml.train(code="x", capability_name="c")
        assert result["status"] == "completed"
        assert sleeps == []  # caught on the first check, never slept

    def test_ramps_then_holds_steady(self, invoker):
        # Steady interval well above the ramp so each step is the ramp value,
        # then the steady value once the schedule is exhausted.
        ml = MLNamespace(
            invoker,
            poll_interval_s=15.0,
            poll_backoff_schedule_s=(2.0, 4.0, 8.0),
        )
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
        }
        # Check-first: 5 polls (4 Running then Succeeded) → 4 sleeps BETWEEN
        # them: ramp 2/4/8 then the steady interval, proving the schedule
        # exhausts into the floor. No leading sleep before the first poll.
        invoker.invoke.side_effect = [
            submission,
            running,
            running,
            running,
            running,
            success,
        ]

        sleeps: list[float] = []
        with patch(
            "fangorn.entmoot.infrastructure.sandbox.sdk.mlops.time.sleep", sleeps.append
        ):
            result = ml.train(code="x", capability_name="c")

        assert result["status"] == "completed"
        assert sleeps == [2.0, 4.0, 8.0, 15.0]

    def test_ramp_step_capped_by_steady_interval(self, invoker):
        # A short steady interval clamps the ramp so it never *lengthens* a
        # deliberately fast poll cadence (and keeps 0.0 test overrides flat).
        ml = MLNamespace(
            invoker,
            poll_interval_s=3.0,
            poll_backoff_schedule_s=(2.0, 4.0, 8.0),
        )
        submission = {
            "text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'
        }
        running = {"text": '{"job_id": "j1", "status": "Running"}\n'}
        success = {
            "text": '{"job_id": "j1", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
        }
        invoker.invoke.side_effect = [submission, running, running, success]

        sleeps: list[float] = []
        with patch(
            "fangorn.entmoot.infrastructure.sandbox.sdk.mlops.time.sleep", sleeps.append
        ):
            ml.train(code="x", capability_name="c")

        # Check-first: 3 polls → 2 sleeps between them. min(2,3)=2, min(4,3)=3 —
        # the ramp never exceeds the steady interval.
        assert sleeps == [2.0, 3.0]


class TestTrainCircuitBreaker:
    """After repeated training failures, ml.train() stops submitting Jobs.

    A run of failed trainings is almost always an infra/data problem the
    agent can't fix by editing its script, so the breaker fails loudly and
    bounds the number of wasted K8s Jobs.
    """

    @pytest.fixture()
    def ml_await(self, invoker):
        return MLNamespace(invoker, poll_interval_s=0.0)

    def _fail_once(self, invoker):
        """Queue a submit + a Failed poll so one train() call raises."""
        invoker.invoke.side_effect = [
            {"text": '{"job_id": "j1", "model_name": "m", "status": "submitted"}\n'},
            {"text": '{"job_id": "j1", "status": "Failed", "error": "boom"}\n'},
        ]

    def test_trips_after_three_consecutive_failures(self, invoker, ml_await):
        # Three real failures, then the breaker refuses to submit a 4th Job.
        for _ in range(3):
            self._fail_once(invoker)
            with pytest.raises(RuntimeError, match="boom"):
                ml_await.train(code="x", capability_name="c")

        invoker.invoke.reset_mock()
        invoker.invoke.side_effect = None
        with pytest.raises(RuntimeError, match="failed in a row"):
            ml_await.train(code="x", capability_name="c")
        # Breaker tripped before any Train tool call was made.
        invoker.invoke.assert_not_called()

    def test_success_resets_the_failure_count(self, invoker, ml_await):
        # Two failures, then a success — the counter resets, so a later run
        # of failures must start over rather than trip early.
        for _ in range(2):
            self._fail_once(invoker)
            with pytest.raises(RuntimeError, match="boom"):
                ml_await.train(code="x", capability_name="c")

        invoker.invoke.side_effect = [
            {"text": '{"job_id": "j2", "model_name": "m", "status": "submitted"}\n'},
            {
                "text": '{"job_id": "j2", "status": "Succeeded", "model_uri": "models:/m/1"}\n'
            },
        ]
        result = ml_await.train(code="x", capability_name="c")
        assert result["status"] == "completed"

        # Next failure is failure #1 again, not #3 — breaker does NOT trip.
        self._fail_once(invoker)
        with pytest.raises(RuntimeError, match="boom"):
            ml_await.train(code="x", capability_name="c")


class TestRegisterEndpoint:
    def test_platform_fields_flow_from_deployment_result(self, invoker, ml):
        """The agent never retypes endpoint_name, model_name, model_uri, or
        output_schema — they come straight out of the training result.
        ``capability_name`` comes from the deployment too, so it's named
        once (at train) rather than re-typed at register time."""
        invoker.invoke.return_value = {
            "text": (
                '{"capability_id": "cap-1", "name": "predict_ship_type", '
                '"workspace_id": "ws-A", "endpoint_name": "mlops-serve-predict-ship-type", '
                '"status": "registered"}\n'
            )
        }
        deployment = {
            "capability_name": "predict_ship_type",
            "endpoint_name": "mlops-serve-predict-ship-type",
            "model_name": "ws-A__predict_ship_type",
            "model_uri": "s3://bucket/artifacts/x",
            "framework": "sklearn",
            "input_schema": {
                "type": "object",
                "properties": {"speed": {"type": "number"}},
                "required": ["speed"],
            },
            "output_schema": {"type": "object", "properties": {}},
            "status": "deployed",
        }
        result = ml.register_endpoint(
            deployment,
            description="Predicts ship type from AIS features.",
            instructions="## Data sources\nais_positions",
        )
        invoker.invoke.assert_called_once()
        tool_name = invoker.invoke.call_args[0][0]
        args = invoker.invoke.call_args[0][1]
        assert tool_name == "roots-mlops-capabilities_RegisterCapability"
        # name comes from deployment — not retyped
        assert args["name"] == "predict_ship_type"
        assert "Data sources" in args["instructions"]
        # Platform-determined fields — all from deployment, untouched
        assert args["endpoint_name"] == "mlops-serve-predict-ship-type"
        assert args["model_name"] == "ws-A__predict_ship_type"
        assert args["model_ref"] == "s3://bucket/artifacts/x"
        assert args["input_schema"]["properties"]["speed"]["type"] == "number"
        assert args["output_schema"] == {"type": "object", "properties": {}}
        assert result["capability_id"] == "cap-1"

    def test_missing_capability_name_raises(self, invoker, ml):
        """Deployment shapes without ``capability_name`` are a hard
        misuse — fail loudly rather than guess."""
        with pytest.raises(ValueError, match="capability_name"):
            ml.register_endpoint(
                {"endpoint_name": "mlops-serve-x", "model_name": "m"},
                description="d",
                instructions="i",
            )

    def test_non_dict_deployment_raises_typeerror(self, invoker, ml):
        """Prevents an obvious misuse — the agent passing a string or None."""
        with pytest.raises(TypeError, match="ml.deploy"):
            ml.register_endpoint(
                "not-a-dict",
                description="d",
                instructions="i",
            )

    def test_input_schema_override_allowed_for_enrichment(self, invoker, ml):
        """The one-and-only case the agent can override a platform field:
        adding per-field descriptions to input_schema."""
        invoker.invoke.return_value = {
            "text": '{"capability_id": "cap-1", "status": "registered"}\n'
        }
        deployment = {
            "capability_name": "classify_weather",
            "endpoint_name": "mlops-serve-classify-weather",
            "model_name": "m",
            "model_uri": "s3://x",
            "input_schema": {
                "type": "object",
                "properties": {"speed": {"type": "number"}},
            },
            "output_schema": {},
        }
        enriched = {
            "type": "object",
            "properties": {"speed": {"type": "number", "description": "knots"}},
        }
        ml.register_endpoint(
            deployment,
            description="d",
            instructions="i",
            input_schema=enriched,
        )
        args = invoker.invoke.call_args[0][1]
        # The override wins
        assert args["input_schema"] == enriched

    def test_missing_model_uri_omits_model_ref(self, invoker, ml):
        """``model_uri`` is the model_ref source — if the deployment didn't
        carry one (unusual but possible), we leave the field out."""
        invoker.invoke.return_value = {
            "text": '{"capability_id": "cap-1", "status": "registered"}\n'
        }
        deployment = {
            "capability_name": "n",
            "endpoint_name": "mlops-serve-n",
            "model_name": "m",
            "input_schema": {},
            "output_schema": {},
        }
        ml.register_endpoint(deployment, description="d", instructions="i")
        args = invoker.invoke.call_args[0][1]
        assert "model_ref" not in args

    def test_eval_metrics_kwarg_forwards_to_tool_args(self, invoker, ml):
        """The agent calls register_endpoint a second time with
        ``eval_metrics=`` after holdout evaluation. The kwarg must
        reach RegisterCapability as an explicit ``eval_metrics`` arg
        so the capability row picks them up."""
        invoker.invoke.return_value = {
            "text": '{"capability_id": "cap-1", "status": "registered"}\n'
        }
        deployment = {
            "capability_name": "classify_weather",
            "endpoint_name": "mlops-serve-classify-weather",
            "model_name": "m",
            "model_uri": "s3://x",
            "input_schema": {},
            "output_schema": {},
        }
        ml.register_endpoint(
            deployment,
            description="d",
            instructions="i",
            eval_metrics={"accuracy": 0.91, "f1": 0.88},
        )
        args = invoker.invoke.call_args[0][1]
        assert args["eval_metrics"] == {"accuracy": 0.91, "f1": 0.88}

    def test_no_eval_metrics_means_key_absent(self, invoker, ml):
        """When the agent hasn't measured yet (initial register call),
        no ``eval_metrics`` key is sent — keeps the tool call minimal."""
        invoker.invoke.return_value = {
            "text": '{"capability_id": "cap-1", "status": "registered"}\n'
        }
        deployment = {
            "capability_name": "classify_weather",
            "endpoint_name": "mlops-serve-classify-weather",
            "model_name": "m",
            "model_uri": "s3://x",
            "input_schema": {},
            "output_schema": {},
        }
        ml.register_endpoint(deployment, description="d", instructions="i")
        args = invoker.invoke.call_args[0][1]
        assert "eval_metrics" not in args


class TestCandidateVersions:
    """The verbs that register, evaluate and publish a candidate version."""

    _DEPLOYMENT = {
        "capability_name": "classify_weather",
        "endpoint_name": "mlops-serve-classify-weather",
        "model_name": "m",
        "model_uri": "models:/m/3",
        "input_schema": {"type": "object", "properties": {"t": {"type": "number"}}},
        "output_schema": {"type": "object"},
        "kind": "tabular",
        "sample_input": {"t": 1.0},
        "artifacts": {"model": {"uri": "s3://b/m/", "model_uri": "models:/m/3"}},
    }

    def test_register_candidate_sends_the_registration_and_provenance(
        self, invoker, ml
    ):
        invoker.invoke.return_value = {
            "text": '{"status": "candidate", "name": "classify_weather", '
            '"version": 2}\n'
        }
        provenance = {"artifacts": self._DEPLOYMENT["artifacts"], "training": {}}

        result = ml.register_candidate(
            self._DEPLOYMENT,
            description="d",
            instructions="i",
            provenance=provenance,
        )

        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_RegisterCapability",
            {
                "name": "classify_weather",
                "description": "d",
                "instructions": "i",
                "endpoint_name": "mlops-serve-classify-weather",
                "model_name": "m",
                "input_schema": self._DEPLOYMENT["input_schema"],
                "output_schema": {"type": "object"},
                "kind": "tabular",
                "sample_input": {"t": 1.0},
                "model_ref": "models:/m/3",
                "candidate": True,
                "provenance": provenance,
            },
        )
        assert result == {
            "status": "candidate",
            "name": "classify_weather",
            "version": 2,
        }

    def test_register_candidate_sends_what_a_rollback_records(self, invoker, ml):
        invoker.invoke.return_value = {"text": '{"version": 3}\n'}

        ml.register_candidate(
            self._DEPLOYMENT,
            description="d",
            instructions="i",
            provenance={},
            eval_metrics={"accuracy": 0.9},
            dataset_ids=["ds-1"],
            rolled_back_from=1,
            rollback_reason="v2 misclassifies storms",
        )

        args = invoker.invoke.call_args[0][1]
        assert args["eval_metrics"] == {"accuracy": 0.9}
        assert args["dataset_ids"] == ["ds-1"]
        assert (args["rolled_back_from"], args["rollback_reason"]) == (
            1,
            "v2 misclassifies storms",
        )

    def test_register_candidate_refuses_a_deployment_without_a_name(self, ml):
        with pytest.raises(ValueError, match="capability_name"):
            ml.register_candidate(
                {"endpoint_name": "e"}, description="d", instructions="i", provenance={}
            )

    @pytest.mark.parametrize(
        "response",
        [
            {"text": '[{"version": 2}, {"version": 1}]'},
            {"items": [{"version": 2}, {"version": 1}]},
        ],
        ids=["text", "items"],
    )
    def test_list_versions_returns_the_versions(self, invoker, ml, response):
        invoker.invoke.return_value = response

        versions = ml.list_versions("w")

        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_ListCapabilityVersions", {"name": "w"}
        )
        assert versions == [{"version": 2}, {"version": 1}]

    def test_list_versions_refuses_a_result_that_is_not_a_list(self, invoker, ml):
        invoker.invoke.return_value = {"text": '{"error": "nope"}'}

        with pytest.raises(RuntimeError, match="could not read the versions"):
            ml.list_versions("w")

    @pytest.mark.parametrize(
        ("target", "sent"), [("weather", {"target": "weather"}), (None, {})]
    )
    def test_evaluate_version_sends_the_holdout_and_metric(
        self, invoker, ml, target, sent
    ):
        invoker.invoke.return_value = {
            "text": '{"name": "w", "version": 2, "evaluation": {"rows": 4}}\n'
        }

        result = ml.evaluate_version(
            "w",
            2,
            holdout_location="s3://b/h.parquet",
            primary_metric="accuracy",
            target=target,
        )

        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_EvaluateCapabilityVersion",
            {
                "name": "w",
                "version": 2,
                "holdout_location": "s3://b/h.parquet",
                "primary_metric": "accuracy",
                **sent,
            },
        )
        assert result["evaluation"] == {"rows": 4}

    def test_publish_version_names_the_version(self, invoker, ml):
        invoker.invoke.return_value = {
            "text": '{"status": "published", "version": 2, "discoverable": true}\n'
        }

        result = ml.publish_version("w", 2)

        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_PublishCapabilityVersion",
            {"name": "w", "version": 2},
        )
        assert result["discoverable"] is True


class TestDeleteCapability:
    def test_delete_capability_hits_roots_mlops_capabilities(self, invoker, ml):
        invoker.invoke.return_value = {
            "text": '{"name": "predict_ship_type", "status": "deleted"}\n'
        }
        result = ml.delete_capability(name="predict_ship_type")
        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_DeleteCapability",
            {"name": "predict_ship_type"},
        )
        assert result["status"] == "deleted"


class TestDeleteEndpoint:
    def test_delete_endpoint_hits_roots_mlops_capabilities(self, invoker, ml):
        """Workers tear down throwaway/losing endpoints to free cluster CPU.

        The real DeleteEndpoint tool emits structured JSON (mirroring
        DeleteCapability), so the SDK parses it into a dict the caller can
        branch on — this mock reproduces that exact wire shape.
        """
        invoker.invoke.return_value = {
            "text": '{"endpoint_name": "mlops-serve-loser", "status": "deleted"}\n'
        }
        result = ml.delete_endpoint(endpoint_name="mlops-serve-loser")
        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_DeleteEndpoint",
            {"endpoint_name": "mlops-serve-loser"},
        )
        assert result == {"endpoint_name": "mlops-serve-loser", "status": "deleted"}


class TestInvokeCapability:
    def test_invoke_targets_the_capability_specific_tool(self, invoker, ml):
        invoker.invoke.return_value = {"text": '{"predictions": [0.87, 0.12, 0.01]}\n'}
        result = ml.invoke_capability(
            name="predict_ship_type",
            payload={"speed": 14.2, "course": 87.3},
        )
        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_predict_ship_type",
            {"speed": 14.2, "course": 87.3},
        )
        assert result["predictions"] == [0.87, 0.12, 0.01]

    def test_empty_payload_is_forwarded_as_is(self, invoker, ml):
        """Capabilities with no required features still round-trip."""
        invoker.invoke.return_value = {"text": '{"predictions": [42]}\n'}
        ml.invoke_capability(name="classify_weather", payload={})
        invoker.invoke.assert_called_once_with(
            "roots-mlops-capabilities_classify_weather", {}
        )


class TestEndpoints:
    def test_endpoints(self, invoker, ml):
        ml.endpoints()
        invoker.invoke.assert_called_once_with("roots-mlops-kserve_ListEndpoints", {})


class TestMLNamespaceOmissions:
    """The agent surface intentionally omits redeploy-only tools.

    ``DeployRegisteredModel`` the MCP tool stays; it just isn't exposed
    via the ``ml.*`` SDK namespace the agent uses.
    """

    def test_deploy_registered_model_not_exposed(self, ml):
        assert not hasattr(ml, "deploy_registered_model"), (
            "DeployRegisteredModel is not an agent verb — the agent "
            "should use train (for ML) or deploy (for "
            "stateless compute), never redeploy a stale model."
        )


class TestDeployStatelessCompute:
    """ml.deploy() deploys source code directly — no training.

    These pin the Deploy call's arg wiring. deploy() now also waits for the
    endpoint to become READY, so they run with ``endpoint_ready_timeout_s=0``
    to skip the wait and inspect the Deploy call directly.
    """

    @pytest.fixture()
    def ml(self, invoker):
        return MLNamespace(invoker, endpoint_ready_timeout_s=0.0)

    def test_deploy_invokes_correct_tool(self, invoker, ml):
        ml.deploy(
            code="def predict(p): return p",
            capability_name="my_func",
            input_schema={"type": "object", "properties": {"x": {"type": "number"}}},
            output_schema={"type": "object", "properties": {"y": {"type": "number"}}},
        )
        deploy_call = invoker.invoke.call_args_list[0]
        assert deploy_call[0][0] == "roots-mlops-training_Deploy"
        payload = deploy_call[0][1]
        assert payload["code"] == "def predict(p): return p"
        assert payload["capability_name"] == "my_func"
        assert "kind" not in payload  # defaults server-side to "compute"

    def test_deploy_with_custom_resources(self, invoker, ml):
        ml.deploy(
            code="def predict(p): return p",
            capability_name="heavy_func",
            input_schema={},
            output_schema={},
            kind="tensor",
            resources={"memory": "4Gi", "cpu": "2"},
        )
        payload = invoker.invoke.call_args_list[0][0][1]
        assert payload["kind"] == "tensor"
        assert payload["resources"] == {"memory": "4Gi", "cpu": "2"}

    def test_deploy_model_uri(self, invoker, ml):
        ml.deploy(
            model_uri="s3://bucket/models/my_model/1/model",
            capability_name="classifier",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            framework="sklearn",
            kind="tabular",
        )
        payload = invoker.invoke.call_args_list[0][0][1]
        assert payload["model_uri"] == "s3://bucket/models/my_model/1/model"
        assert payload["framework"] == "sklearn"
        assert payload["kind"] == "tabular"
        assert "code" not in payload


class TestDeployWaitsForReady:
    """deploy() blocks until the endpoint is serving, deterministically.

    Returning at ISVC-create time made the next step (predict/register) hit an
    endpoint still pulling its image, which a weaker agent misread as failure
    and thrashed on. deploy() now polls GetEndpoint to READY and hands back a
    guaranteed-callable deployment.
    """

    def _deploy(self, ml):
        return ml.deploy(
            model_uri="s3://b/m/1/model",
            capability_name="quake",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            framework="sklearn",
        )

    def test_returns_ready_once_endpoint_is_ready(self, invoker):
        submit = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "deployed"}\n'
        }
        pending = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "PENDING", "ready": false}\n'
        }
        ready = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "READY", '
            '"ready": true, "url": "http://quake.svc"}\n'
        }
        invoker.invoke.side_effect = [submit, pending, ready]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        result = self._deploy(ml)

        assert result["ready"] is True
        assert result["endpoint_status"] == "READY"
        assert result["url"] == "http://quake.svc"
        # Deploy, then two GetEndpoint polls (PENDING → READY).
        assert invoker.invoke.call_count == 3
        assert (
            invoker.invoke.call_args_list[1][0][0] == "roots-mlops-kserve_GetEndpoint"
        )

    def test_not_ready_at_timeout_returns_cause_not_raise(self, invoker):
        submit = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "deployed"}\n'
        }
        failed = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "FAILED", '
            '"ready": false, "status_message": "model artifact failed to load"}\n'
        }
        invoker.invoke.side_effect = [submit, failed]
        ml = MLNamespace(invoker, poll_interval_s=0.0, endpoint_ready_timeout_s=0.0)

        result = self._deploy(ml)

        assert result["ready"] is False
        assert result["endpoint_status"] == "FAILED"
        assert "failed to load" in result["status_message"]
        assert "ml.endpoint_status" in result["note"]

    def test_should_stop_ends_the_wait_not_ready(self, invoker):
        submit = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "deployed"}\n'
        }
        pending = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "PENDING", '
            '"ready": false}\n'
        }
        invoker.invoke.side_effect = [submit, pending]
        ml = MLNamespace(
            invoker,
            poll_interval_s=0.0,
            endpoint_ready_timeout_s=60.0,
            should_stop=lambda: True,
        )

        result = self._deploy(ml)

        assert result["ready"] is False
        assert result["stopped"] is True
        assert result["endpoint_name"] == "mlops-serve-quake"
        # Deploy, then one GetEndpoint poll before the stop is seen.
        assert invoker.invoke.call_count == 2

    def test_publishes_progress_while_pending(self, invoker):
        submit = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "deployed"}\n'
        }
        pending = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "PENDING", "ready": false}\n'
        }
        ready = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "READY", "ready": true}\n'
        }
        invoker.invoke.side_effect = [submit, pending, ready]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        self._deploy(ml)

        assert invoker.publish_status.called
        msg = invoker.publish_status.call_args[0][0]
        assert "Deploying" in msg and "ready" in msg

    def test_lookup_error_treated_as_pending(self, invoker):
        submit = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "deployed"}\n'
        }
        ready = {
            "text": '{"endpoint_name": "mlops-serve-quake", "status": "READY", "ready": true}\n'
        }
        invoker.invoke.side_effect = [submit, RuntimeError("not found yet"), ready]
        ml = MLNamespace(invoker, poll_interval_s=0.0)

        result = self._deploy(ml)

        assert result["ready"] is True

    def test_endpoint_status_maps_to_get_endpoint(self, invoker):
        invoker.invoke.return_value = {
            "text": '{"endpoint_name": "e1", "status": "READY", "ready": true}\n'
        }
        ml = MLNamespace(invoker)
        result = ml.endpoint_status("e1")
        assert invoker.invoke.call_args[0][0] == "roots-mlops-kserve_GetEndpoint"
        assert invoker.invoke.call_args[0][1] == {"endpoint_name": "e1"}
        assert result["ready"] is True


class TestMLflowReadAccess:
    def test_experiments(self, invoker, ml):
        ml.experiments()
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_ListExperiments", {"max_results": 50}
        )

    def test_experiment_by_name(self, invoker, ml):
        ml.experiment("weather-classification")
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_GetExperiment",
            {"experiment": "weather-classification"},
        )

    def test_runs(self, invoker, ml):
        ml.runs("weather-classification", max_results=10)
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_ListRuns",
            {"experiment": "weather-classification", "max_results": 10},
        )

    def test_run_by_id(self, invoker, ml):
        ml.run("abc123")
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_GetRun", {"run_id": "abc123"}
        )

    def test_models(self, invoker, ml):
        ml.models()
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_ListRegisteredModels", {"max_results": 50}
        )

    def test_model(self, invoker, ml):
        ml.model("weather")
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_GetRegisteredModel", {"model_name": "weather"}
        )

    def test_metrics(self, invoker, ml):
        invoker.invoke.return_value = {
            "text": '{"model_name": "weather", "run_id": "run-1", '
            '"metrics": {"f1": 0.91}}\n'
        }
        result = ml.metrics("weather")
        assert result["metrics"]["f1"] == 0.91
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_GetTrainingMetrics", {"model_name": "weather"}
        )

    def test_metrics_by_job_id(self, invoker, ml):
        invoker.invoke.return_value = {
            "text": '{"model_name": "weather", "run_id": "run-1", '
            '"metrics": {"f1": 0.91}}\n'
        }
        result = ml.metrics(job_id="job-1")
        assert result["metrics"]["f1"] == 0.91
        invoker.invoke.assert_called_once_with(
            "roots-mlops-training_GetTrainingMetrics", {"job_id": "job-1"}
        )

    def test_metrics_requires_exactly_one_of_model_name_or_job_id(self, invoker, ml):
        with pytest.raises(ValueError, match="exactly one"):
            ml.metrics()
        with pytest.raises(ValueError, match="exactly one"):
            ml.metrics("weather", job_id="job-1")
        invoker.invoke.assert_not_called()

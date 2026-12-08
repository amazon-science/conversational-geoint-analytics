"""Tests for the automl SDK namespace and the build status it returns."""

import inspect
from typing import Any
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.domain.local_tool_suites import AUTOML_STATUS_INVOKE_TIMEOUT
from fangorn.entmoot.domain.models.build import BUILD_STATUS_DEFAULT_WAIT_S
from fangorn.entmoot.domain.models.sandbox import TurnStop
from fangorn.entmoot.infrastructure.sandbox.sdk.automl import AutomlNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.results import BuildStatusResult
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import describe_scoped_catalog
from fangorn.heartwood.utils.naming import MAX_CAPABILITY_NAME_LENGTH

RECIPE: dict[str, Any] = {"training_code": "train()"}


@pytest.fixture
def invoker() -> MagicMock:
    mock = MagicMock()
    mock.invoke.return_value = {
        "build_id": "b-1",
        "status": "queued",
        "spec": {"capability_name": "weather"},
    }
    return mock


@pytest.fixture
def automl(invoker: MagicMock) -> AutomlNamespace:
    return AutomlNamespace(invoker)


class TestVerbs:
    def test_submit_sends_the_spec_with_the_handles_dataset_id(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        build = automl.submit(
            objective="Predict the weather.",
            capability_name="weather",
            task_type="classification",
            recipe=RECIPE,
            dataset=MagicMock(id="ds-1"),
            target="weather",
            primary_metric="accuracy",
        )

        tool, arguments = invoker.invoke.call_args.args
        assert tool == "entmoot-local_SubmitBuild"
        assert arguments["spec"]["dataset_id"] == "ds-1"
        assert arguments["spec"]["recipe"] == RECIPE
        assert build.status == "queued"

    def test_a_compute_submit_sends_no_dataset(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        automl.submit(
            objective="Score distances.",
            capability_name="distance",
            task_type="compute",
            recipe={"predictor_code": "def predict(p): return p"},
        )

        assert "dataset_id" not in invoker.invoke.call_args.args[1]["spec"]

    def test_status_waits_briefly_by_default_under_the_bridge_timeout(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        automl.status()

        tool, arguments = invoker.invoke.call_args.args
        assert tool == "entmoot-local_GetBuildStatus"
        assert arguments == {"wait_s": 10.0}
        assert invoker.invoke.call_args.kwargs == {
            "timeout": AUTOML_STATUS_INVOKE_TIMEOUT
        }

    def test_a_longer_wait_is_asked_for_by_name(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        automl.status("b-1", wait_s=120.0)

        assert invoker.invoke.call_args.args[1] == {"wait_s": 120.0, "build_id": "b-1"}

    def test_the_status_docstring_states_the_default_wait(self) -> None:
        doc = " ".join((inspect.getdoc(AutomlNamespace.status) or "").split())

        assert f"{BUILD_STATUS_DEFAULT_WAIT_S:.0f} seconds" in doc

    def test_the_submit_docstring_states_the_enforced_name_limit(self) -> None:
        """The docstring is the model-builder's catalogue entry."""
        doc = " ".join((inspect.getdoc(AutomlNamespace.submit) or "").split())

        assert f"at most {MAX_CAPABILITY_NAME_LENGTH} characters" in doc

    def test_a_turn_checks_an_unfinished_build_once(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        automl.status()

        with pytest.raises(RuntimeError, match="end your turn"):
            automl.status(wait_s=30.0)
        assert invoker.invoke.call_count == 1

    def test_checking_again_after_the_refusal_ends_the_turn(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        automl.status()
        with pytest.raises(RuntimeError):
            automl.status()
        invoker.end_turn.assert_not_called()

        with pytest.raises(RuntimeError):
            automl.status()

        invoker.end_turn.assert_called_once_with(TurnStop.BUILD_STILL_RUNNING)

    @pytest.mark.parametrize("cluster", [True, False])
    def test_a_turn_remembers_a_build_the_cluster_failed(
        self, invoker: MagicMock, automl: AutomlNamespace, cluster: bool
    ) -> None:
        invoker.invoke.return_value = {
            "build_id": "b-1",
            "status": "failed",
            "result": {
                "outcome": "failed",
                "build_id": "b-1",
                "stage": "train",
                "error": "boom",
                "cluster": cluster,
            },
        }

        automl.status()

        assert automl.cluster_failure == ("b-1" if cluster else None)

    def test_a_finished_build_can_be_checked_again(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        invoker.invoke.return_value["status"] = "failed"

        automl.status()
        automl.status()

        assert invoker.invoke.call_count == 2

    def test_cancel_names_the_build(
        self, invoker: MagicMock, automl: AutomlNamespace
    ) -> None:
        automl.cancel("b-1")

        assert invoker.invoke.call_args.args == (
            "entmoot-local_CancelBuild",
            {"build_id": "b-1"},
        )


class TestCatalogue:
    """The catalogue an agent reads is what decides the verbs it reaches for."""

    def test_builds_offers_following_a_build_but_not_submitting_one(self) -> None:
        catalogue = describe_scoped_catalog(frozenset({"builds"}))

        assert "builds.status(" in catalogue
        assert "builds.cancel(" in catalogue
        assert "submit" not in catalogue

    def test_automl_offers_all_three_verbs(self) -> None:
        catalogue = describe_scoped_catalog(frozenset({"automl"}))

        for verb in ("submit", "status", "cancel"):
            assert f"automl.{verb}(" in catalogue


class TestBuildStatusResult:
    @pytest.mark.parametrize(
        ("payload", "done", "completed", "shown"),
        [
            (
                {"status": "running"},
                False,
                False,
                "status=running: not done. It keeps going after this turn ends, "
                "so report that and end the turn instead of checking again.>",
            ),
            (
                {
                    "status": "completed",
                    "result": {
                        "outcome": "completed",
                        "build_id": "b-1",
                        "capability_name": "weather",
                        "capability_id": "c-1",
                        "endpoint_name": "e-1",
                        "primary_metric": "accuracy",
                        "metric_value": 0.91234,
                        "baseline_value": 0.33333,
                    },
                },
                True,
                True,
                "COMPLETED accuracy=0.9123 (random guessing: 0.3333)>",
            ),
            (
                {
                    "status": "failed",
                    "result": {
                        "outcome": "failed",
                        "build_id": "b-1",
                        "stage": "train",
                        "error": "KeyError: 'weather'\nTraceback ...",
                    },
                },
                True,
                False,
                "FAILED at train: KeyError: 'weather'>",
            ),
            (
                {
                    "status": "failed",
                    "result": {
                        "outcome": "failed",
                        "build_id": "b-1",
                        "stage": "train",
                        "error": "the training job did not finish within 120s",
                        "cluster": True,
                    },
                },
                True,
                False,
                "FAILED at train: the training job did not finish within 120s. "
                "This came from the cluster, not the build: tell the user, and do "
                "not build again unless they ask>",
            ),
        ],
    )
    def test_outcome_gates_and_one_line_summary(
        self, payload: dict[str, Any], done: bool, completed: bool, shown: str
    ) -> None:
        build = BuildStatusResult.model_validate({
            "build_id": "b-1",
            "spec": {"capability_name": "weather"},
            **payload,
        })

        assert (build.done, build.completed) == (done, completed)
        assert repr(build) == f"<Build b-1 weather {shown}"

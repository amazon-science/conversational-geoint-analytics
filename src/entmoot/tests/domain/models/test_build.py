"""Tests for BuildSpec validation."""

from typing import Any

import pytest
from pydantic import ValidationError

from fangorn.entmoot.domain.models.build import BuildSpec


def _spec(**overrides: Any) -> dict[str, Any]:
    """A valid classification spec, with top-level or recipe fields replaced."""
    recipe = {
        "training_code": "train()",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "sample_input": {"temperature": 21.0},
        "description": "Predicts the weather.",
        "instructions": "Pass temperature.",
    }
    spec: dict[str, Any] = {
        "objective": "Predict the weather from sensor readings.",
        "capability_name": "weather_classifier",
        "task_type": "classification",
        "dataset_id": "ds-1",
        "target": "weather",
        "primary_metric": "accuracy",
        "recipe": recipe,
    }
    for key, value in overrides.items():
        if key.startswith("recipe."):
            recipe[key.removeprefix("recipe.")] = value
        else:
            spec[key] = value
    return spec


class TestBuildSpec:
    @pytest.mark.parametrize(
        "overrides",
        [
            {},
            {"task_type": "regression", "primary_metric": "r2"},
            {
                "task_type": "anomaly_detection",
                "target": None,
                "primary_metric": "anomaly_rate",
            },
            {
                "task_type": "compute",
                "dataset_id": None,
                "target": None,
                "primary_metric": None,
                "recipe.training_code": None,
                "recipe.predictor_code": "def predict(payload): ...",
            },
        ],
        ids=["classification", "regression", "anomaly", "compute"],
    )
    def test_accepts_a_complete_spec_for_each_task(self, overrides: dict) -> None:
        assert BuildSpec.model_validate(_spec(**overrides))

    @pytest.mark.parametrize(
        ("overrides", "missing"),
        [
            ({"target": None}, "target"),
            ({"dataset_id": None}, "dataset_id"),
            ({"recipe.training_code": None}, "recipe.training_code"),
            (
                {
                    "task_type": "compute",
                    "primary_metric": None,
                    "recipe.training_code": None,
                },
                "recipe.predictor_code",
            ),
        ],
    )
    def test_names_the_missing_field(self, overrides: dict, missing: str) -> None:
        with pytest.raises(ValidationError, match=f"missing {missing}"):
            BuildSpec.model_validate(_spec(**overrides))

    def test_rejects_a_metric_that_does_not_suit_the_task(self) -> None:
        with pytest.raises(ValidationError, match="'r2' does not suit classification"):
            BuildSpec.model_validate(_spec(primary_metric="r2"))

    def test_rejects_training_code_on_a_compute_build(self) -> None:
        overrides = {
            "task_type": "compute",
            "primary_metric": None,
            "recipe.predictor_code": "def predict(payload): ...",
        }
        with pytest.raises(ValidationError, match="compute build has no"):
            BuildSpec.model_validate(_spec(**overrides))

    def test_rejects_a_capability_name_that_is_not_mcp_safe(self) -> None:
        with pytest.raises(ValidationError, match="capability_name"):
            BuildSpec.model_validate(_spec(capability_name="weather model"))


class TestInferenceScript:
    SCRIPT = {
        "code": "raw = data.sources.ais(where=$params.where)",
        "params": {"where": "sog > 0"},
        "description": "Scores AIS positions.",
    }

    def test_accepts_a_script_that_can_run(self) -> None:
        spec = BuildSpec.model_validate(
            _spec(**{"recipe.inference_script": self.SCRIPT})
        )

        assert spec.recipe.inference_script is not None
        assert spec.recipe.inference_script.params == {"where": "sog > 0"}

    def test_a_spec_needs_no_script(self) -> None:
        assert BuildSpec.model_validate(_spec()).recipe.inference_script is None

    @pytest.mark.parametrize(
        ("script", "problem"),
        [
            ({"code": "x = $params.where", "params": {}}, "$params.{where} not in"),
            ({"code": "def broken(:", "params": {}}, "SyntaxError"),
            ({"code": "  ", "params": {}}, "code is empty"),
        ],
        ids=["missing-param", "syntax-error", "empty"],
    )
    def test_refuses_a_script_that_cannot_run(self, script: dict, problem: str) -> None:
        with pytest.raises(ValidationError) as refused:
            BuildSpec.model_validate(_spec(**{"recipe.inference_script": script}))

        assert "recipe.inference_script" in str(refused.value)
        assert problem in str(refused.value)

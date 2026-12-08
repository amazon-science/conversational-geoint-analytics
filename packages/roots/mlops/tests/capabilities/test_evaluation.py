"""Tests for pure held-out prediction scoring."""

from __future__ import annotations

from typing import Any

import pytest

from fangorn.heartwood.enums import CapabilityKind
from fangorn.roots.mlops.capabilities.evaluation import (
    HIGHER_IS_BETTER,
    SUPPORTED_METRICS,
    EvaluationInputError,
    EvaluationScore,
    MetricRegression,
    metric_regression,
    score_predictions,
    unevaluable_reason,
)


def _score(metric: str, value: float) -> EvaluationScore:
    return EvaluationScore(primary_metric=metric, metric_value=value, rows=40)


class TestClassificationScores:
    @pytest.mark.parametrize(
        ("primary_metric", "expected"),
        [
            ("accuracy", 0.75),
            ("balanced_accuracy", 0.8333333333333334),
            ("f1_macro", 0.7777777777777777),
            ("f1_weighted", 0.75),
        ],
    )
    def test_calculates_the_requested_metric_and_uniform_baseline(
        self, primary_metric: str, expected: float
    ) -> None:
        result = score_predictions(
            ["clear", "rain", "rain", "storm"],
            primary_metric=primary_metric,
            target=["clear", "rain", "storm", "storm"],
        )

        assert result.primary_metric == primary_metric
        assert result.metric_value == pytest.approx(expected)
        assert result.baseline_value is not None
        assert 0.0 <= result.baseline_value <= 1.0
        assert result.rows == 4


class TestRegressionScores:
    @pytest.mark.parametrize(
        ("primary_metric", "expected", "baseline"),
        [
            ("r2", 0.8, 0.0),
            ("mae", 0.5, 1.0),
            ("rmse", 0.5, 1.118033988749895),
        ],
    )
    def test_calculates_a_metric_against_a_mean_predictor(
        self, primary_metric: str, expected: float, baseline: float
    ) -> None:
        result = score_predictions(
            [1.5, 2.5, 2.5, 3.5],
            primary_metric=primary_metric,
            target=[1.0, 2.0, 3.0, 4.0],
        )

        assert result.metric_value == pytest.approx(expected)
        assert result.baseline_value == pytest.approx(baseline)
        assert result.rows == 4

    def test_refuses_r2_for_a_one_row_holdout(self) -> None:
        with pytest.raises(EvaluationInputError, match="at least two"):
            score_predictions([1.0], primary_metric="r2", target=[1.0])


class TestAnomalyRate:
    def test_calculates_the_fraction_of_boolean_and_zero_one_flags(self) -> None:
        result = score_predictions([False, 1, 0, True], primary_metric="anomaly_rate")

        assert result.metric_value == pytest.approx(0.5)
        assert result.baseline_value is None
        assert result.rows == 4

    def test_reads_scikit_learn_outlier_labels(self) -> None:
        result = score_predictions([-1, 1, 1, 1], primary_metric="anomaly_rate")

        assert result.metric_value == 0.25
        assert result.baseline_value is None

    @pytest.mark.parametrize(
        "predictions",
        [["anomaly", "normal"], [-1, 0], [-1, True], [2, 1], [1, 1, 1], [1.0, 1]],
    )
    def test_refuses_an_ambiguous_flag_encoding(
        self, predictions: list[object]
    ) -> None:
        with pytest.raises(EvaluationInputError, match="boolean or 0/1"):
            score_predictions(predictions, primary_metric="anomaly_rate")

    def test_reads_all_true_as_every_row_flagged(self) -> None:
        result = score_predictions([True, True], primary_metric="anomaly_rate")

        assert result.metric_value == 1.0

    def test_refuses_a_target_for_anomaly_detection(self) -> None:
        with pytest.raises(EvaluationInputError, match="does not accept a target"):
            score_predictions([True], primary_metric="anomaly_rate", target=[True])


class TestInputValidation:
    def test_refuses_an_unknown_metric(self) -> None:
        with pytest.raises(EvaluationInputError, match="Unsupported primary_metric"):
            score_predictions([1], primary_metric="precision", target=[1])

    def test_refuses_a_prediction_count_that_differs_from_the_holdout(self) -> None:
        with pytest.raises(EvaluationInputError, match="different number"):
            score_predictions(
                ["rain"], primary_metric="accuracy", target=["rain", "storm"]
            )

    def test_refuses_non_finite_regression_predictions(self) -> None:
        with pytest.raises(EvaluationInputError, match="finite"):
            score_predictions([float("nan"), 1.0], primary_metric="mae", target=[0, 1])


class TestMetricRegression:
    def test_every_supported_metric_says_which_way_is_better(self) -> None:
        assert set(HIGHER_IS_BETTER) == SUPPORTED_METRICS

    @pytest.mark.parametrize(
        ("metric", "previous", "current", "worse"),
        [
            ("accuracy", 0.9, 0.8, True),
            ("accuracy", 0.8, 0.9, False),
            ("f1_weighted", 0.7, 0.7, False),
            ("r2", 0.5, 0.4, True),
            ("rmse", 1.0, 2.0, True),
            ("mae", 2.0, 1.0, False),
        ],
    )
    def test_compares_in_the_metrics_better_direction(
        self, metric: str, previous: float, current: float, worse: bool
    ) -> None:
        result = metric_regression(_score(metric, previous), _score(metric, current))

        assert result == MetricRegression(
            metric=metric, previous=previous, current=current, worse=worse
        )

    @pytest.mark.parametrize(
        ("previous", "current"),
        [
            (None, _score("accuracy", 0.9)),
            (_score("accuracy", 0.9), None),
            (_score("accuracy", 0.9), _score("f1_macro", 0.9)),
            (_score("anomaly_rate", 0.1), _score("anomaly_rate", 0.2)),
        ],
        ids=["no-previous", "no-current", "different-metrics", "no-direction"],
    )
    def test_reports_nothing_it_cannot_compare(
        self, previous: EvaluationScore | None, current: EvaluationScore | None
    ) -> None:
        assert metric_regression(previous, current) is None


class TestUnevaluableReason:
    @pytest.mark.parametrize(
        ("kind", "properties", "evaluable"),
        [
            (CapabilityKind.TABULAR, {"speed": {"type": "number"}}, True),
            (CapabilityKind.COMPUTE, {"tags": {"type": "array"}}, True),
            (CapabilityKind.TABULAR, {"dataset": {"type": "object"}}, False),
            (
                CapabilityKind.TABULAR,
                {"dataset": {"anyOf": [{"type": "null"}, {"type": "object"}]}},
                False,
            ),
            (CapabilityKind.TENSOR, {"speed": {"type": "number"}}, False),
        ],
        ids=["tabular", "compute", "handle", "optional-handle", "tensor"],
    )
    def test_only_a_row_of_values_can_be_scored(
        self, kind: CapabilityKind, properties: dict[str, Any], evaluable: bool
    ) -> None:
        schema = {"type": "object", "properties": properties}

        assert (unevaluable_reason(kind, schema) is None) is evaluable

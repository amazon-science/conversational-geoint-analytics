"""Score capability endpoint predictions against a held-out data set.

The scorer is deliberately independent of S3, HTTP, and MCP. The evaluation
handler reads the holdout and invokes the endpoint through its registered
transport; this module validates the resulting vectors and calculates the
metric and baseline deterministically. It also owns which capabilities can be
scored this way and which way each metric is better.
"""

from __future__ import annotations

from collections.abc import Sequence
from numbers import Real
from typing import Any, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from sklearn.dummy import DummyClassifier, DummyRegressor
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    f1_score,
    mean_absolute_error,
    r2_score,
    root_mean_squared_error,
)

from fangorn.heartwood.enums import CapabilityKind
from fangorn.roots.mlops.common.capability_transport import has_dataset_ref_property

_CLASSIFICATION_METRICS = frozenset({
    "accuracy",
    "balanced_accuracy",
    "f1_macro",
    "f1_weighted",
})
_REGRESSION_METRICS = frozenset({"r2", "mae", "rmse"})
_ANOMALY_METRIC = "anomaly_rate"
SUPPORTED_METRICS = frozenset(
    _CLASSIFICATION_METRICS | _REGRESSION_METRICS | {_ANOMALY_METRIC}
)
# Whether a higher value is the better model, for every supported metric.
# anomaly_rate has no better direction: more flags is not a better model, nor
# fewer.
HIGHER_IS_BETTER: dict[str, bool | None] = {
    **dict.fromkeys(_CLASSIFICATION_METRICS, True),
    "r2": True,
    "mae": False,
    "rmse": False,
    _ANOMALY_METRIC: None,
}
# Kinds whose input is one row of named values, which a holdout row is.
_ROW_KINDS = frozenset({CapabilityKind.TABULAR, CapabilityKind.COMPUTE})


class EvaluationScore(BaseModel):
    """One metric calculated from endpoint predictions on a holdout."""

    model_config = ConfigDict(frozen=True)

    primary_metric: str
    metric_value: float
    baseline_value: float | None = None
    rows: int = Field(gt=0)


class Scored(Protocol):
    """An evaluation's metric and value, as a stored evaluation carries them."""

    @property
    def primary_metric(self) -> str: ...

    @property
    def metric_value(self) -> float: ...


class MetricRegression(BaseModel):
    """How a published version's evaluation compares with the one it replaced.

    Reported only; a worse score never stops a publish.
    """

    model_config = ConfigDict(frozen=True)

    metric: str
    previous: float
    current: float
    # Lower for accuracy, F1 and r2, higher for mae and rmse. Equal is not worse.
    worse: bool


class EvaluationInputError(ValueError):
    """The holdout or endpoint response cannot be evaluated."""


def unevaluable_reason(
    kind: CapabilityKind, input_schema: dict[str, Any] | None
) -> str | None:
    """Why a capability with this interface cannot be scored on holdout rows.

    Args:
        kind: The capability's transport kind.
        input_schema: The capability's input JSON Schema.

    Returns:
        The reason, or None when a holdout row is a valid input to it.
    """
    if kind not in _ROW_KINDS:
        return (
            "Only tabular and compute capabilities can be evaluated from a row "
            f"holdout; this one is {CapabilityKind(kind).value}."
        )
    if has_dataset_ref_property(input_schema):
        return (
            "A capability whose input includes a dataset handle cannot be "
            "evaluated from a row holdout yet."
        )
    return None


def metric_regression(
    previous: Scored | None, current: Scored | None
) -> MetricRegression | None:
    """Compare a published version's evaluation with the replaced one's.

    Args:
        previous: The replaced version's evaluation, if it had one.
        current: The published version's evaluation.

    Returns:
        The comparison, or None when either evaluation is missing, they measured
        different metrics, or the metric has no better direction.
    """
    if previous is None or current is None:
        return None
    metric = current.primary_metric
    higher_is_better = HIGHER_IS_BETTER.get(metric)
    if metric != previous.primary_metric or higher_is_better is None:
        return None
    before, after = previous.metric_value, current.metric_value
    return MetricRegression(
        metric=metric,
        previous=before,
        current=after,
        worse=after < before if higher_is_better else after > before,
    )


def score_predictions(
    predictions: Sequence[Any],
    *,
    primary_metric: str,
    target: Sequence[Any] | None = None,
) -> EvaluationScore:
    """Score endpoint predictions and calculate the corresponding baseline.

    Classification uses a seeded uniform ``DummyClassifier``. Regression uses
    a mean ``DummyRegressor``. Anomaly detection has no label column or
    baseline, so its metric is the fraction of predictions that flag an
    anomaly.

    Args:
        predictions: One scalar endpoint prediction for each holdout row.
        primary_metric: Accuracy, F-score, regression, or anomaly metric name.
        target: Holdout labels. Omit only for ``anomaly_rate``.

    Returns:
        The metric, baseline when labels exist, and evaluated row count.

    Raises:
        EvaluationInputError: The metric, vectors, or anomaly flags are invalid.
    """
    values = list(predictions)
    if not values:
        raise EvaluationInputError("The holdout has no rows to evaluate.")

    if primary_metric == _ANOMALY_METRIC:
        if target is not None:
            raise EvaluationInputError("anomaly_rate does not accept a target column.")
        return EvaluationScore(
            primary_metric=primary_metric,
            metric_value=_anomaly_rate(values),
            rows=len(values),
        )

    if primary_metric not in SUPPORTED_METRICS:
        valid = sorted(SUPPORTED_METRICS)
        raise EvaluationInputError(
            f"Unsupported primary_metric {primary_metric!r}; choose one of "
            f"{', '.join(valid)}."
        )
    if target is None:
        raise EvaluationInputError(f"{primary_metric} requires a target column.")

    labels = list(target)
    if len(labels) != len(values):
        raise EvaluationInputError(
            "The endpoint returned a different number of predictions than holdout rows "
            f"({len(values)} != {len(labels)})."
        )
    if primary_metric in _CLASSIFICATION_METRICS:
        return _classification_score(labels, values, primary_metric)
    return _regression_score(labels, values, primary_metric)


def _classification_score(
    target: list[Any], predictions: list[Any], primary_metric: str
) -> EvaluationScore:
    """Calculate a classification metric and seeded uniform baseline."""
    features = np.zeros((len(target), 1))
    try:
        baseline = DummyClassifier(strategy="uniform", random_state=0)
        baseline.fit(features, target)
        baseline_predictions = baseline.predict(features)
        if primary_metric == "accuracy":
            value = accuracy_score(target, predictions)
            baseline_value = accuracy_score(target, baseline_predictions)
        elif primary_metric == "balanced_accuracy":
            value = balanced_accuracy_score(target, predictions)
            baseline_value = balanced_accuracy_score(target, baseline_predictions)
        else:
            average = "macro" if primary_metric == "f1_macro" else "weighted"
            value = f1_score(target, predictions, average=average, zero_division=0)
            baseline_value = f1_score(
                target, baseline_predictions, average=average, zero_division=0
            )
    except (TypeError, ValueError) as e:
        raise EvaluationInputError(
            f"Could not calculate {primary_metric} from the target and predictions: {e}"
        ) from e
    return EvaluationScore(
        primary_metric=primary_metric,
        metric_value=_finite(value, primary_metric),
        baseline_value=_finite(baseline_value, f"baseline_{primary_metric}"),
        rows=len(target),
    )


def _regression_score(
    target: list[Any], predictions: list[Any], primary_metric: str
) -> EvaluationScore:
    """Calculate a regression metric and mean-predictor baseline."""
    expected = _numeric(target, "target")
    actual = _numeric(predictions, "predictions")
    if primary_metric == "r2" and len(expected) < 2:
        raise EvaluationInputError("r2 requires at least two holdout rows.")

    baseline = DummyRegressor(strategy="mean")
    features = np.zeros((len(expected), 1))
    baseline.fit(features, expected)
    baseline_predictions = baseline.predict(features)
    if primary_metric == "r2":
        value = r2_score(expected, actual)
        baseline_value = r2_score(expected, baseline_predictions)
    elif primary_metric == "mae":
        value = mean_absolute_error(expected, actual)
        baseline_value = mean_absolute_error(expected, baseline_predictions)
    else:
        value = root_mean_squared_error(expected, actual)
        baseline_value = root_mean_squared_error(expected, baseline_predictions)
    return EvaluationScore(
        primary_metric=primary_metric,
        metric_value=_finite(value, primary_metric),
        baseline_value=_finite(baseline_value, f"baseline_{primary_metric}"),
        rows=len(expected),
    )


def _numeric(values: list[Any], name: str) -> np.ndarray:
    """Return finite floating point values, or name the invalid vector."""
    try:
        numbers = np.asarray(values, dtype=float)
    except (TypeError, ValueError) as e:
        raise EvaluationInputError(f"The {name} values must be numeric: {e}") from e
    if not np.isfinite(numbers).all():
        raise EvaluationInputError(f"The {name} values must all be finite numbers.")
    return numbers


def _finite(value: float, metric: str) -> float:
    """Reject NaN and infinity, which would make an evaluation unusable."""
    result = float(value)
    if not np.isfinite(result):
        raise EvaluationInputError(f"{metric} produced a non-finite value.")
    return result


def _anomaly_rate(predictions: list[Any]) -> float:
    """Calculate the fraction of predictions flagged as anomalies.

    Flags are booleans or 0/1 (1 is an anomaly), or scikit-learn's outlier
    labels, -1 for an anomaly and 1 for normal, which are read that way when any
    prediction is -1. Numbers that are all 1 are refused: they are every row an
    anomaly as flags and none as outlier labels, and guessing could invert the
    answer.
    """
    sklearn_labels = any(
        isinstance(p, Real) and not isinstance(p, bool) and p == -1 for p in predictions
    )
    if all(
        isinstance(p, Real) and not isinstance(p, bool) and p == 1 for p in predictions
    ):
        raise EvaluationInputError(
            "anomaly_rate cannot read predictions that are all 1: that is every "
            "row an anomaly as 0/1 flags and none as scikit-learn -1/1 outlier "
            "labels. Predict a boolean or 0/1 flag (1 is an anomaly), such as "
            "IsolationForest's predict(X) == -1."
        )
    allowed = (-1, 1) if sklearn_labels else (0, 1)
    flags: list[int] = []
    for prediction in predictions:
        if isinstance(prediction, bool) and not sklearn_labels:
            flags.append(int(prediction))
        elif (
            isinstance(prediction, Real)
            and not isinstance(prediction, bool)
            and prediction in allowed
        ):
            flags.append(int(prediction == (-1 if sklearn_labels else 1)))
        else:
            raise EvaluationInputError(
                "anomaly_rate requires every prediction to be a boolean or 0/1 "
                "flag, or every one a scikit-learn -1/1 outlier label."
            )
    return sum(flags) / len(flags)

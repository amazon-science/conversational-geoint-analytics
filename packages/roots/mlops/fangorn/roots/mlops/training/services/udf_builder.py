"""Builds DuckDB Arrow UDFs from fitted ML models.

Converts a loaded sklearn/xgboost model into a DuckDB Arrow UDF that
receives feature columns as PyArrow ChunkedArrays and returns predictions.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

_JSONSCHEMA_TO_DUCKDB: dict[str, str] = {
    "number": "DOUBLE",
    "integer": "BIGINT",
    "boolean": "BOOLEAN",
    "string": "VARCHAR",
}


def build_arrow_udf(
    model: Any,
    feature_order: list[str],
    input_schema: dict[str, Any],
) -> tuple[Callable, list[str], str]:
    """Build a DuckDB Arrow UDF from a fitted model.

    ``feature_order`` may name the model's *raw* inputs rather than its
    final features: a pipeline whose first step is the capability's own
    feature engineering takes the source columns and derives the rest
    itself. That works here as long as the pipeline is row-preserving —
    see :func:`_make_predict`.

    Args:
        model: Fitted sklearn or xgboost model with a .predict() method.
        feature_order: Column names in the order the model expects.
        input_schema: JSON Schema for the model's input (with properties).

    Returns:
        Tuple of (udf_callable, param_duckdb_types, return_duckdb_type).
        The callable accepts N PyArrow ChunkedArrays and returns a PyArrow Array.
    """
    properties = input_schema.get("properties", {})
    param_types = [
        _JSONSCHEMA_TO_DUCKDB.get(
            properties.get(col, {}).get("type", "number"), "DOUBLE"
        )
        for col in feature_order
    ]

    return_type = _infer_return_type(model)
    udf_fn = _make_udf_function(model, feature_order, return_type)

    return udf_fn, param_types, return_type


def _make_udf_function(
    model: Any, feature_order: list[str], return_type: str
) -> Callable:
    """Create a UDF function with the exact parameter count DuckDB expects.

    DuckDB inspects the function signature to validate parameter count,
    so we dynamically compile a function with N positional parameters.
    Each parameter is a PyArrow ChunkedArray.
    """
    param_names = [f"_c{i}" for i in range(len(feature_order))]
    params_str = ", ".join(param_names)
    func_code = f"def _udf({params_str}):\n    return _predict([{params_str}])"
    ns: dict[str, Any] = {"_predict": _make_predict(model, feature_order, return_type)}
    exec(func_code, ns)  # noqa: S102  # nosec B102, nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    fn = ns["_udf"]
    fn.__name__ = "__fangorn_score_udf"
    fn.__qualname__ = "__fangorn_score_udf"
    return fn


def _wants_named_features(model: Any) -> bool:
    """Whether the model must be fed a named-column frame, not an ndarray.

    A pipeline whose first step is the capability's feature engineering
    selects its inputs *by name* (``df["speed"]``), so a positionally
    stacked ndarray raises — or, worse, silently reads the wrong column.

    Two signals, either sufficient:

    * ``feature_names_in_`` is set, i.e. sklearn recorded the columns the
      model was fitted on.
    * The model is a Pipeline. A hand-written transformer usually never
      calls sklearn's ``_validate_data``, so it sets no
      ``feature_names_in_`` — the exact case that matters most here would
      otherwise go undetected. Feeding a frame to a Pipeline fitted on an
      ndarray is harmless: the frame reaches a *transformer* first, so the
      column names never hit an estimator that would reject them.

    A bare estimator without ``feature_names_in_`` still gets an ndarray;
    handing xgboost a frame whose names don't match its booster's
    ``f0..fN`` would fail on a feature-name mismatch.
    """
    if getattr(model, "feature_names_in_", None) is not None:
        return True
    return hasattr(model, "steps")


def _make_predict(model: Any, feature_order: list[str], return_type: str) -> Callable:
    """Return the inner prediction function that the generated UDF calls.

    The UDF contract is one prediction per input row, so this rejects a
    model that changes the row count instead of letting DuckDB fail on a
    length mismatch with an opaque Arrow error. An aggregating pipeline
    (many raw rows → one feature row) genuinely cannot run here: it has to
    see whole groups, which a row-wise UDF never gives it.
    """
    named = _wants_named_features(model)

    def predict(arrays: list) -> pa.Array:
        columns = [
            arr.combine_chunks().to_numpy(zero_copy_only=False) for arr in arrays
        ]
        n_rows = len(columns[0]) if columns else 0
        if named:
            X: Any = pd.DataFrame(dict(zip(feature_order, columns, strict=True)))
        else:
            X = np.column_stack(columns)
        predictions = model.predict(X)
        if len(predictions) != n_rows:
            raise ValueError(
                f"Model returned {len(predictions)} predictions for {n_rows} "
                "input rows. ScoreDataset appends one prediction per row, so "
                "it can only score row-preserving models. A model whose "
                "pipeline aggregates (many raw rows → one feature row) must "
                "be invoked as a capability instead — that path hands the "
                "endpoint the whole dataset, so it can group."
            )
        if return_type == "VARCHAR":
            return pa.chunked_array([pa.array(predictions.astype(str))])
        return pa.chunked_array([pa.array(predictions, type=pa.float64())])

    return predict


def _infer_return_type(model: Any) -> str:
    """Infer the DuckDB return type from the model's output.

    Classifiers that output string labels → VARCHAR.
    Everything else (regressors, classifiers with numeric labels) → DOUBLE.
    """
    if hasattr(model, "classes_"):
        classes = model.classes_
        if hasattr(classes, "dtype") and classes.dtype.kind in ("U", "S", "O"):
            return "VARCHAR"
    return "DOUBLE"

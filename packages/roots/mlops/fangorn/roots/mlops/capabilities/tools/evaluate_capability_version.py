"""Evaluate a candidate capability version on its training holdout."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from io import BytesIO
from typing import Any

import httpx
import numpy as np
import pandas as pd
from botocore.exceptions import ClientError
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.aws import workspace_s3_client
from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.core.s3 import is_missing_object, parse_s3_uri
from fangorn.roots.core.schema_fields import FEATURE_ORDER_EXTENSION
from fangorn.roots.core.workspace_location import require_workspace_location
from fangorn.roots.mlops.capabilities._dynamic import (
    canonical_capability_name,
    classify_predict_error,
    predict_until_ready,
)
from fangorn.roots.mlops.capabilities.app import app, config, tool_scope
from fangorn.roots.mlops.capabilities.clients import EndpointVerificationError
from fangorn.roots.mlops.capabilities.evaluation import (
    SUPPORTED_METRICS,
    EvaluationInputError,
    score_predictions,
    unevaluable_reason,
)
from fangorn.roots.mlops.capabilities.store import (
    CapabilityEvaluation,
    CapabilityVersion,
    VersionState,
)
from fangorn.roots.mlops.common.capability_transport import (
    TransportBuildError,
    get_transport,
)
from fangorn.roots.mlops.common.holdouts import is_holdout_location

_ANOMALY_METRIC = "anomaly_rate"
_JSON = "application/json"


@app.tool(
    name="EvaluateCapabilityVersion",
    description=(
        "Score a tabular or compute candidate capability version on the held-out "
        "rows its training Job wrote. The holdout must be in this workspace and "
        "contain the capability's input columns (for compute, at least its "
        "required ones) plus target for classification or regression. "
        "The server invokes the candidate endpoint in bounded batches through its "
        "registered transport, writes one immutable evaluation with the endpoint "
        "it scored, and returns its metric and baseline. anomaly_rate needs no "
        "target; its predictions must be boolean or 0/1 flags, or scikit-learn "
        "-1/1 outlier labels; numbers that are all 1 read both ways and are "
        "refused. Dataset-handle capabilities cannot be evaluated yet."
    ),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def evaluate_capability_version(
    ctx: Context,
    name: str = Field(description="Candidate capability name."),
    version: int = Field(ge=1, description="Candidate version number."),
    holdout_location: str = Field(
        description="s3:// location of the training Job's Parquet holdout."
    ),
    primary_metric: str = Field(
        description=(
            "Metric to calculate: accuracy, balanced_accuracy, f1_macro, "
            "f1_weighted, r2, mae, rmse, or anomaly_rate."
        )
    ),
    target: str | None = Field(
        default=None,
        description=(
            "Holdout label column. Required except when primary_metric is anomaly_rate."
        ),
    ),
) -> list[TextContent]:
    """Evaluate a candidate endpoint exactly once before it is published."""
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        if not workspace_id:
            tc.raise_error(
                "Workspace id missing on request context.", ErrorCode.AUTH_REQUIRED
            )
        name = canonical_capability_name(name)
        require_workspace_location(
            holdout_location,
            workspace_id=workspace_id,
            bucket=config.s3_bucket,
            data_prefix=config.data_prefix,
            argument="holdout_location",
        )
        if not is_holdout_location(
            holdout_location,
            workspace_id=workspace_id,
            bucket=config.s3_bucket,
            data_prefix=config.data_prefix,
        ):
            tc.raise_error(
                "holdout_location must be a Parquet holdout written by a "
                "training Job in this workspace.",
                ErrorCode.VALIDATION_ERROR,
            )
        candidate = await tc.store.get_version(workspace_id, name, version)
        if candidate is None:
            tc.raise_error(
                f"Capability version {version} of {name!r} was not found in this "
                "workspace.",
                ErrorCode.TOOL_NOT_FOUND,
            )
        if candidate.state is not VersionState.CANDIDATE:
            tc.raise_error(
                f"Capability version {version} of {name!r} is {candidate.state.value}, "
                "not a candidate that can be evaluated.",
                ErrorCode.VALIDATION_ERROR,
            )
        refusal = unevaluable_reason(candidate.info.kind, candidate.info.input_schema)
        if refusal:
            tc.raise_error(refusal, ErrorCode.VALIDATION_ERROR)
        if candidate.evaluation:
            if _matches_request(
                candidate.evaluation, holdout_location, primary_metric, target
            ):
                return _response(name, candidate.version, candidate.evaluation, tc)
            tc.raise_error(
                f"Capability version {version} of {name!r} already has an "
                "immutable evaluation.",
                ErrorCode.VALIDATION_ERROR,
            )

        try:
            holdout = await _read_holdout(holdout_location, workspace_id)
            features, labels = _holdout_vectors(
                holdout,
                input_schema=candidate.info.input_schema,
                kind=CapabilityKind(candidate.info.kind),
                primary_metric=primary_metric,
                target=target,
                max_rows=config.evaluation_max_rows,
            )
            await tc.verifier.verify_belongs_to(
                candidate.info.endpoint_name, workspace_id
            )
            predictions = await _predict_batches(tc, candidate, features)
            score = score_predictions(
                predictions,
                primary_metric=primary_metric,
                target=labels,
            )
        except EvaluationInputError as e:
            tc.raise_error(str(e), ErrorCode.VALIDATION_ERROR)
        except TransportBuildError as e:
            tc.raise_error(
                f"Could not prepare a holdout row for prediction: {e}",
                ErrorCode.VALIDATION_ERROR,
            )
        except EndpointVerificationError as e:
            tc.raise_error(str(e), ErrorCode.WORKSPACE_ACCESS_DENIED)
        except httpx.HTTPError as e:
            # tool_scope passes the McpError through without logging it.
            logger.warning(
                "Candidate endpoint evaluation failed",
                endpoint=candidate.info.endpoint_name,
                holdout=holdout_location,
                error=str(e),
            )
            tc.raise_error(
                f"Candidate endpoint evaluation failed: {e}", classify_predict_error(e)
            )
        except Exception as e:
            logger.exception(
                "Could not read or evaluate a holdout",
                endpoint=candidate.info.endpoint_name,
                holdout=holdout_location,
            )
            tc.raise_error(
                f"Could not read or evaluate the holdout: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        evaluation = CapabilityEvaluation(
            endpoint_name=candidate.info.endpoint_name,
            holdout_location=holdout_location,
            target=target,
            primary_metric=score.primary_metric,
            metric_value=score.metric_value,
            baseline_value=score.baseline_value,
            rows=score.rows,
        )
        recorded = await tc.store.record_evaluation(
            workspace_id, name, version, evaluation
        )
        if recorded is None:
            tc.raise_error(
                f"Capability version {version} of {name!r} was deleted while it "
                "was being evaluated.",
                ErrorCode.TOOL_NOT_FOUND,
            )
        if recorded.state is not VersionState.CANDIDATE:
            tc.raise_error(
                f"Capability version {version} of {name!r} changed to "
                f"{recorded.state.value} while it was being evaluated.",
                ErrorCode.VALIDATION_ERROR,
            )
        if recorded.evaluation is None:
            tc.raise_error(
                f"Capability version {version} of {name!r} did not record its "
                "evaluation.",
                ErrorCode.INVOCATION_ERROR,
            )
        if not _matches_request(
            recorded.evaluation, holdout_location, primary_metric, target
        ):
            tc.raise_error(
                f"Capability version {version} of {name!r} was evaluated by another "
                "request while this request was running.",
                ErrorCode.VALIDATION_ERROR,
            )
        return _response(name, recorded.version, recorded.evaluation, tc)


async def _read_holdout(location: str, workspace_id: str) -> pd.DataFrame:
    """Read one Parquet holdout with the workspace's read credentials.

    Raises:
        EvaluationInputError: Nothing was written at ``location``.
    """
    bucket, key = parse_s3_uri(location)
    async with workspace_s3_client(workspace_id) as s3:
        try:
            response = await s3.get_object(Bucket=bucket, Key=key)
        except ClientError as e:
            if is_missing_object(e):
                raise EvaluationInputError(
                    f"No holdout at {location}: its training Job wrote none."
                ) from e
            raise
        body = await response["Body"].read()
    return await asyncio.to_thread(pd.read_parquet, BytesIO(body))


def _holdout_vectors(
    holdout: pd.DataFrame,
    *,
    input_schema: dict[str, Any],
    kind: CapabilityKind,
    primary_metric: str,
    target: str | None,
    max_rows: int,
) -> tuple[list[dict[str, Any]], list[Any] | None]:
    """Select the rows callers would send, and an optional label column."""
    if len(holdout) > max_rows:
        raise EvaluationInputError(
            f"The holdout has {len(holdout)} rows, above the evaluation limit "
            f"of {max_rows}."
        )
    if primary_metric not in SUPPORTED_METRICS:
        valid = ", ".join(sorted(SUPPORTED_METRICS))
        raise EvaluationInputError(
            f"Unsupported primary_metric {primary_metric!r}; choose one of {valid}."
        )
    if primary_metric == _ANOMALY_METRIC:
        if target is not None:
            raise EvaluationInputError("anomaly_rate does not accept a target column.")
        labels = None
    elif target is None:
        raise EvaluationInputError(f"{primary_metric} requires a target column.")
    else:
        labels = _column(holdout, target, "target").tolist()

    columns = _input_columns(holdout, input_schema, kind)
    if target in columns:
        raise EvaluationInputError(
            "The target column must not also be an input feature."
        )
    features = holdout.loc[:, columns]
    if features.isnull().to_numpy().any():
        raise EvaluationInputError("The holdout has missing feature values.")
    return [_json_row(row) for row in features.to_dict(orient="records")], labels


def _input_columns(
    holdout: pd.DataFrame, input_schema: dict[str, Any], kind: CapabilityKind
) -> list[str]:
    """The declared inputs to send, in the transport's persisted order.

    A tabular model is sent every feature it declares, so the holdout must have
    them all. A compute endpoint receives only what a caller passes, so an
    optional input the holdout lacks is left out.
    """
    declared = _feature_names(input_schema)
    if not declared:
        raise EvaluationInputError(
            "The candidate input schema has no feature columns to evaluate."
        )
    needed = (
        set(declared)
        if kind is CapabilityKind.TABULAR
        else set(input_schema.get("required") or [])
    )
    missing = sorted(name for name in needed if name not in holdout.columns)
    if missing:
        raise EvaluationInputError(
            f"The holdout lacks the input column(s) {', '.join(missing)}."
        )
    columns = [name for name in declared if name in holdout.columns]
    if not columns:
        raise EvaluationInputError(
            "The holdout has none of the candidate's input columns."
        )
    return columns


def _json_row(row: dict[str, Any]) -> dict[str, Any]:
    """A holdout row JSON can carry: a Parquet array cell reads as a numpy array."""
    return {
        name: value.tolist() if isinstance(value, np.ndarray) else value
        for name, value in row.items()
    }


def _feature_names(input_schema: dict[str, Any]) -> list[str]:
    """Return feature columns in the transport's persisted training order."""
    properties = input_schema.get("properties") or {}
    order = input_schema.get(FEATURE_ORDER_EXTENSION)
    if isinstance(order, list) and all(
        isinstance(name, str) and name in properties for name in order
    ):
        return list(order)
    return list(properties)


def _column(holdout: pd.DataFrame, name: str, purpose: str) -> pd.Series:
    """Return a named holdout column or give the caller a useful error."""
    if name not in holdout.columns:
        raise EvaluationInputError(f"The holdout has no {purpose} column {name!r}.")
    values = holdout[name]
    if values.isnull().any():
        raise EvaluationInputError(
            f"The holdout {purpose} column {name!r} has missing values."
        )
    return values


async def _predict_batches(
    tc: Any, candidate: CapabilityVersion, rows: list[dict[str, Any]]
) -> list[Any]:
    """Invoke a candidate in bounded batches of its holdout rows."""
    transport = get_transport(candidate.info.kind)
    predictions: list[Any] = []
    for batch in _batches(rows, config.evaluation_batch_size):
        body = _batch_wire(transport, candidate.info.input_schema, batch)
        response = await predict_until_ready(
            predict=tc.predict,
            endpoint_name=candidate.info.endpoint_name,
            body=body,
            content_type=_JSON,
            ready_timeout_s=config.invoke_ready_timeout,
            poll_interval_s=config.invoke_poll_interval,
        )
        predictions.extend(_predictions(transport.from_wire(response), len(batch)))
    return predictions


def _batches(
    rows: list[dict[str, Any]], batch_size: int
) -> Iterator[list[dict[str, Any]]]:
    """Yield consecutive, non-empty batches while preserving holdout order."""
    for start in range(0, len(rows), batch_size):
        yield rows[start : start + batch_size]


def _batch_wire(
    transport: Any, input_schema: dict[str, Any], rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Combine the transport's one-row requests into one KServe batch body.

    Each row goes through the capability's own transport, so a batch carries
    exactly what a caller's single call would: tabular wraps each value in a
    one-element list, compute sends the row as it is.
    """
    instances: list[dict[str, Any]] = []
    for row in rows:
        body, content_type = transport.to_wire(input_schema, row)
        if (
            content_type != _JSON
            or not isinstance(body, dict)
            or not isinstance(body.get("instances"), list)
            or len(body["instances"]) != 1
            or not isinstance(body["instances"][0], dict)
        ):
            raise EvaluationInputError(
                "The capability's transport did not produce one JSON instance per "
                "holdout row."
            )
        instances.append(body["instances"][0])
    return {"instances": instances}


def _predictions(response: Any, expected_rows: int) -> list[Any]:
    """Extract one scalar prediction for every row in a KServe batch response."""
    values = response.get("predictions") if isinstance(response, dict) else None
    if not isinstance(values, list) or len(values) != expected_rows:
        raise EvaluationInputError(
            "The endpoint must return one prediction for each holdout row in a batch."
        )
    return [_scalar(value) for value in values]


def _scalar(value: Any) -> Any:
    """One row's prediction, from either serving runtime's batch answer.

    KServe's built-in runtimes answer a batch with a flat list. The platform's
    predictor harness, which serves every endpoint deployed with code, answers
    with each row's own response, so a row arrives as ``{"predictions": [x]}``.
    """
    if isinstance(value, dict):
        inner = value.get("predictions")
        if isinstance(inner, list) and len(inner) == 1:
            value = inner[0]
    if isinstance(value, (dict, list)):
        raise EvaluationInputError("The endpoint predictions must be scalar values.")
    return value


def _matches_request(
    evaluation: CapabilityEvaluation,
    holdout_location: str,
    primary_metric: str,
    target: str | None,
) -> bool:
    """Whether an existing immutable evaluation satisfies this same request."""
    return (
        evaluation.holdout_location == holdout_location
        and evaluation.primary_metric == primary_metric
        and evaluation.target == target
    )


def _response(
    name: str, version: int, evaluation: CapabilityEvaluation, tc: Any
) -> list[TextContent]:
    """Return one consistent evaluation response."""
    return tc.text_response(
        json.dumps({
            "name": name,
            "version": version,
            "evaluation": evaluation.model_dump(mode="json"),
        })
    )

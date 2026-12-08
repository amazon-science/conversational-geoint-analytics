"""ScoreDataset tool — batch scoring via in-process ML model."""

from __future__ import annotations

from textwrap import dedent
from typing import Any

import pyarrow as pa
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.duckdb import (
    DuckDBResultTypes,
    build_read_expr,
    sql_quote_identifier,
)
from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.server import read_client_ctx
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.feature_resolution import (
    resolve_feature_order,
)
from fangorn.roots.mlops.training.services.model_resolver import resolve_model_uri
from fangorn.roots.mlops.training.services.udf_builder import build_arrow_udf


@app.tool(
    name="ScoreDataset",
    description=dedent(
        """
        Apply a trained ML model to score an entire dataset in a single operation.

        Resolves the model through the MLflow registry and runs vectorized
        predictions against the dataset using DuckDB. Returns a new dataset with predictions
        appended as an additional column.

        Use this tool when you need to apply a trained model across
        a dataset (or filtered subset) rather than invoking it row-by-row.

        Required inputs:
        - dataset: The dataset to score (WorkspaceObject with location)
        - model_uri: Registered model URI, models:/<name>[/<version>], from the
          ml.train() / GetTrainingJobStatus result. The model must be
          registered in the caller's workspace; raw s3:// URIs are rejected.
        - input_schema: JSON Schema with feature definitions (from RegisterCapability)

        The input_schema SHOULD include the x-fangorn-feature-order extension
        or have properties in the correct order for the model. When it names
        no feature columns — a capability that takes a dataset reference and
        engineers its own features — the columns are read from the model
        itself (its MLflow signature, else its fitted feature names), and the
        model's pipeline derives the rest.

        Only row-preserving models can be scored this way: one prediction is
        appended per input row. A model that aggregates (many raw rows → one
        feature row) must be invoked as a capability instead.

        Example: Score all vessels in a dataset with a fishing classifier:
          model_uri: "models:/ws-abc__fishing_classifier"
          input_schema: {"properties": {"speed": {"type": "number"}, ...},
                         "x-fangorn-feature-order": ["speed", "length", ...]}
          where_clause: "vessel_type != 'fishing'"
        """
    ),
)
async def score_dataset(
    ctx: Context,
    dataset: WorkspaceObject = Field(
        description="Dataset to score. Must have a location (S3 URI) and table_name."
    ),
    model_uri: str = Field(
        description=(
            "Registered model URI, models:/<name>[/<version>], from the Train "
            "result (e.g., models:/ws-abc__fishing_classifier). Must belong to "
            "the caller's workspace; raw s3:// URIs are rejected."
        )
    ),
    input_schema: dict[str, Any] = Field(
        description=(
            "JSON Schema describing model input features. Should include "
            "'properties' with feature definitions, and ideally "
            "'x-fangorn-feature-order' for correct column ordering. If it "
            "declares no feature columns (e.g. it takes a dataset "
            "reference), the columns are read from the model itself."
        )
    ),
    framework: str = Field(
        default="sklearn",
        description="Model framework: 'sklearn' or 'xgboost'.",
    ),
    output_column: str = Field(
        default="prediction",
        description="Name for the output prediction column.",
    ),
    where_clause: str | None = Field(
        default=None,
        description='Optional SQL WHERE clause to filter rows before scoring (e.g., "speed > 0").',
    ),
    result_name: str | None = Field(
        default=None,
        description="Human-readable name for the result dataset.",
    ),
) -> list[TextContent]:
    """Score an entire dataset with a trained ML model."""
    async with tool_scope(ctx) as tc:
        client_meta = read_client_ctx(ctx)
        tool_call = client_meta.get("tool_call", {})
        tool_call_id = tool_call.get("tool_call_id")
        if not tool_call_id:
            tc.raise_error(
                "Missing tool_call_id in request metadata.",
                ErrorCode.INVOCATION_ERROR,
            )

        if framework not in ("sklearn", "xgboost"):
            tc.raise_error(
                f"Unsupported framework: {framework}. Use 'sklearn' or 'xgboost'.",
                ErrorCode.INVOCATION_ERROR,
            )

        # Workspace ownership only: a raw s3:// URI carries no ownership
        # (MLflow artifact paths are keyed by experiment id, not workspace),
        # so it is refused. This does not make loading safe: the model is
        # unpickled in this shared pod, so a user's own crafted cloudpickle
        # model (Train runs agent-written code) still runs code here.
        if not model_uri.startswith("models:/"):
            tc.raise_error(
                "model_uri must be a registered model URI, "
                f"models:/<name>[/<version>], got: {model_uri!r}. Pass the "
                "model_uri from the ml.train() / GetTrainingJobStatus result.",
                ErrorCode.INVOCATION_ERROR,
            )
        artifact = await resolve_model_uri(
            model_uri,
            workspace_id=tc.workspace_id,
            mlflow=tc.mlflow,
            s3_session=tc.s3_session,
        )

        try:
            cached = await tc.model_loader.load(artifact.s3_uri, framework)
        except Exception as e:
            logger.exception(f"Failed to load model: {e}")
            tc.raise_error(
                f"Failed to load model from {model_uri}: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        # The schema is only one of three places the column order can come
        # from, and it is the weakest — a dataset-reference capability
        # declares no columns at all. Resolve after the load so the model
        # itself can answer.
        feature_order, effective_schema = await resolve_feature_order(
            input_schema=input_schema,
            model=cached.model,
            model_uri=artifact.s3_uri,
        )
        if not feature_order:
            tc.raise_error(
                "Could not determine the model's input columns. Pass an "
                "input_schema whose 'properties' name the feature columns "
                "(ideally with 'x-fangorn-feature-order'), or log the model "
                "with an MLflow signature so its columns can be read from "
                "the artifact.",
                ErrorCode.SCHEMA_MISMATCH,
            )

        logger.info(
            f"ScoreDataset: scoring {dataset.table_name} with {len(feature_order)} features "
            f"(framework={framework})"
        )

        try:
            udf_fn, param_types, return_type = build_arrow_udf(
                model=cached.model,
                feature_order=feature_order,
                input_schema=effective_schema,
            )
        except Exception as e:
            logger.exception(f"Failed to build UDF: {e}")
            tc.raise_error(
                f"Failed to build scoring function: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        read_expr = build_read_expr(dataset.location)
        # Quoted, not merely wrapped: feature_order now has three possible
        # sources (the caller's input_schema, the MLflow signature read out of
        # the artifact, and the estimator's feature_names_in_ — see
        # resolve_feature_order), and the last two originate in an
        # agent-authored training script. A name containing a double quote
        # would otherwise close the identifier and inject into the statement.
        feature_cols = ", ".join(sql_quote_identifier(col) for col in feature_order)
        udf_name = "__fangorn_score_udf"

        sql = (
            f"SELECT *, {udf_name}({feature_cols}) "  # nosec B608 -- udf_name is a module constant; feature_cols and output_column are sql_quote_identifier()-escaped (sources: caller schema, MLflow signature, feature_names_in_); read_expr from build_read_expr; where_clause, appended below, is an intentional caller-supplied SQL filter fragment (read-only DuckDB over workspace parquet) and is NOT escaped
            f"AS {sql_quote_identifier(output_column)} "
            f"FROM {read_expr}"
        )
        if where_clause:
            sql += f" WHERE {where_clause}"

        # Execute with temporary UDF — return Arrow to avoid pandas memory overhead
        # Model loading above stays on the platform role (MLflow artifacts are
        # not workspace data); the dataset read signs as the caller's workspace.
        try:
            result: pa.Table = await tc.duckdb_pool.query_with_udf(
                sql=sql,
                udf_name=udf_name,
                udf_fn=udf_fn,
                udf_param_types=param_types,
                udf_return_type=return_type,
                result_type=DuckDBResultTypes.ARROW,
                workspace_id=tc.workspace_id,
            )
        except ScopedStorageUnavailableError:
            raise
        except TimeoutError:
            tc.raise_error(
                "Scoring query timed out. Try filtering with a where_clause "
                "to reduce the dataset size.",
                ErrorCode.TIMEOUT,
            )
        except Exception as e:
            logger.exception(f"Scoring query failed: {e}")
            tc.raise_error(
                f"Scoring query failed: {e}",
                ErrorCode.QUERY_ERROR,
            )

        row_count = result.num_rows
        title = result_name or f"Scored: {dataset.table_name}"

        # Carry the source's dimensions raw; persist() re-forms each axis
        # against the written schema (finalize_dimensions).
        wo = WorkspaceObject(
            id=tool_call_id,
            workspace_id=tc.workspace_id,
            title=title,
            description=f"ScoreDataset: {framework} model applied to {dataset.table_name}",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="",
            table_name=dataset.table_name,
            dimensions=dataset.dimensions,
        )

        col_count = len(result.schema)
        preview_rows = min(5, row_count)
        preview = result.slice(0, preview_rows).to_pandas().to_string()
        summary = (
            f"Scored {row_count} rows with {len(feature_order)} features → "
            f"'{output_column}' column added. "
            f"{col_count} total columns. "
            f"Preview (first {preview_rows}):\n{preview}"
        )

        try:
            return await tc.storage.persist(
                ctx=ctx,
                table=result,
                workspace_object=wo,
                summary=summary,
            )
        except Exception as e:
            logger.exception(f"Failed to persist scoring results: {e}")
            tc.raise_error(
                f"Failed to persist results: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

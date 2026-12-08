"""DeployRegisteredModel tool — redeploy an already-registered MLflow model."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.models import ResourceHints, ServedArtifact
from fangorn.roots.mlops.training.naming import endpoint_name_for
from fangorn.roots.mlops.training.services.model_resolver import resolve_model_uri
from fangorn.roots.mlops.training.services.model_signature import schemas_for_model
from fangorn.roots.mlops.training.services.scoping import (
    scope_model,
    strip_model_prefix,
)
from fangorn.roots.mlops.training.services.serving_artifact import prepare_serving_uri


@app.tool(
    name="DeployRegisteredModel",
    description=dedent("""
        Deploy a previously trained, registered model as a KServe
        endpoint — without retraining.

        Reuses an existing MLflow registered model version. Useful for
        redeploying a known-good model, serving a historical version,
        or spinning up a fresh endpoint for a model trained elsewhere.

        Workspace-scoped: the model must be registered under your
        workspace (i.e. exist in ml.models()).
    """),
)
async def deploy_registered_model(
    ctx: Context,
    model_name: str = Field(
        description="Registered model name (short form or workspace-scoped)."
    ),
    version: str = Field(
        default="",
        description="Model version to deploy. Defaults to the latest version.",
    ),
    framework: str = Field(default="sklearn", description="Model framework."),
    resources: str = Field(
        default="{}",
        description="JSON resource hints: memory_gb, cpu, gpu, runtime_image.",
    ),
    endpoint_name: str = Field(
        default="",
        description=(
            "Override endpoint name. Defaults to ``mlops-serve-<model>-v<version>``."
        ),
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id

        try:
            raw_resources = (
                json.loads(resources) if isinstance(resources, str) else resources
            )
            parsed_resources = ResourceHints(**(raw_resources or {}))
        except (json.JSONDecodeError, ValueError) as e:
            tc.raise_error(f"Invalid resources: {e}", ErrorCode.QUERY_ERROR)

        scoped = scope_model(model_name, workspace_id)

        try:
            versions = await tc.mlflow.get_latest_versions(scoped)
        except Exception as e:
            tc.raise_error(
                f"Model '{model_name}' not found: {e}", ErrorCode.INVOCATION_ERROR
            )
        if not versions:
            tc.raise_error(
                f"Registered model '{model_name}' has no versions to deploy.",
                ErrorCode.INVOCATION_ERROR,
            )

        if version:
            target = next((v for v in versions if v.version == version), None)
            if target is None:
                tc.raise_error(
                    f"Version '{version}' not found for model '{model_name}'.",
                    ErrorCode.INVOCATION_ERROR,
                )
        else:
            target = max(versions, key=lambda v: int(v.version))

        # Route through the shared resolver so this path picks up the
        # same workspace-prefix enforcement, structured error mapping,
        # "never ship a non-S3 URI to KServe" Pydantic gate, and MLmodel
        # artifact probe that the Deploy tool uses. ``scoped`` is already
        # workspace-prefixed by ``scope_model`` above, so the resolver's
        # prefix check is a no-op here — the value is in catching future
        # drift (e.g. MLflow returning a non-S3 artifact root because
        # someone changed the tracking server config) and in refusing to
        # deploy a version whose artifact prefix is empty.
        artifact = await resolve_model_uri(
            f"models:/{scoped}/{target.version}",
            workspace_id=workspace_id,
            mlflow=tc.mlflow,
            s3_session=tc.s3_session,
        )
        model_uri = artifact.s3_uri

        # KServe's built-in servers glob the storageUri dir for model files by
        # extension and crash on >1 match. MLflow logs input_example.json +
        # serving_input_example.json into the same flat dir as the model, and
        # xgbserver counts .json as a model format — so a normally-logged model
        # crash-loops. Hand KServe a clean copy that excludes those example
        # files (the schema is read from MLmodel below, not the examples).
        try:
            serving_uri = await prepare_serving_uri(tc.s3_session, model_uri)
        except Exception as e:
            logger.exception(f"Could not prepare the model artifact: {e}")
            tc.raise_error(
                f"Could not prepare model artifact {model_uri} for serving: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        # Copy the backing run's fangorn.* tags onto the ISVC so the
        # capability transport (and any other invoker reading endpoint
        # metadata) can see feature_columns etc.
        annotations: dict[str, str] = {}
        if target.run_id:
            try:
                run_data = await tc.mlflow.get_run(target.run_id)
                if run_data and getattr(run_data, "tags", None):
                    for key, value in run_data.tags.items():  # nosec B110
                        if key.startswith("fangorn."):
                            annotations[key] = value
            except Exception as e:
                logger.warning(f"MLflow run lookup failed: {e}")

        execution_id = None
        try:
            execution_id = tc.worker.execution_id
        except Exception:  # nosec B110
            pass
        if execution_id:
            annotations["fangorn.execution_id"] = execution_id

        if not endpoint_name:
            short = strip_model_prefix(scoped, workspace_id)
            endpoint_name = endpoint_name_for(f"{short}-v{target.version}")

        try:
            await tc.kserve.create_inference_service(
                name=endpoint_name,
                model_uri=serving_uri,
                framework=framework,
                runtime_image=parsed_resources.runtime_image,
                resources={
                    "requests": {"memory": "256Mi", "cpu": "250m"},
                    "limits": {"memory": "1Gi", "cpu": "1"},
                },
                workspace_id=workspace_id,
                annotations=annotations,
            )
        except Exception as e:
            logger.exception(f"Deploy failed: {e}")
            tc.raise_error(f"Deploy failed: {e}", ErrorCode.INVOCATION_ERROR)

        input_schema, output_schema = await schemas_for_model(model_uri)

        # A trained model with no readable signature yields an empty input
        # schema → the registered capability advertises no features → every
        # invocation 500s ("no features to predict on"). Fail the deploy here
        # with an actionable message instead of shipping a dead capability.
        if not (input_schema or {}).get("properties"):
            tc.raise_error(
                f"Model {model_uri} has no input signature, so the capability "
                "would have no features and could not be invoked. Re-train "
                "logging a signature: mlflow.<flavor>.log_model(..., signature="
                "mlflow.models.infer_signature(X_test, model.predict(X_test))).",
                ErrorCode.INVOCATION_ERROR,
            )

        response_data = {
            "endpoint_name": endpoint_name,
            "model_uri": model_uri,
            "model_name": strip_model_prefix(scoped, workspace_id),
            "version": target.version,
            "framework": framework,
            "status": "deployed",
            "input_schema": input_schema,
            "output_schema": output_schema,
            "artifacts": {
                "model": ServedArtifact(
                    uri=serving_uri, model_uri=f"models:/{scoped}/{target.version}"
                ).model_dump(exclude_none=True)
            },
        }

        lines = [
            json.dumps(response_data),
            "",
            "# Registered Model Deployed",
            "",
            f"**Endpoint:** {endpoint_name}",
            f"**Model:** {strip_model_prefix(scoped, workspace_id)} v{target.version}",
            f"**Framework:** {framework}",
        ]
        return tc.text_response("\n".join(lines))

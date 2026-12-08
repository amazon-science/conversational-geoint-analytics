"""Deploy tool — deploy compute functions or trained models to KServe."""

from __future__ import annotations

import json
from collections import OrderedDict
from textwrap import dedent
from typing import TYPE_CHECKING

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.core.storage import format_workspace_data_prefix
from fangorn.roots.mlops.training.app import app, config, tool_scope
from fangorn.roots.mlops.training.models import ServedArtifact
from fangorn.roots.mlops.training.models.serving import SERVED_MODEL_ANNOTATION
from fangorn.roots.mlops.training.naming import endpoint_name_for
from fangorn.roots.mlops.training.services.model_resolver import (
    exact_model_uri,
    resolve_model_uri,
)
from fangorn.roots.mlops.training.services.predictor_artifact import (
    MAX_CODE_BYTES,
    PredictorCodeRefusedError,
    stage_model_for_predictor,
    staged_model_prefix,
    upload_predictor_code,
    verify_predictor_code,
)
from fangorn.roots.mlops.training.services.scoping import scope_model
from fangorn.roots.mlops.training.services.serving_artifact import prepare_serving_uri
from fangorn.roots.mlops.training.validation import validate_predict_symbol

if TYPE_CHECKING:
    from fangorn.roots.mlops.training.context import MlopsToolContext

MAX_DEPLOY_ATTEMPTS = 2
_MAX_TRACKED = 256
_deploy_attempts: OrderedDict[str, int] = OrderedDict()


@app.tool(
    name="Deploy",
    description=dedent("""
        Deploy a predictor as a KServe endpoint. Three modes:

        1. **Stateless compute** (code=): Deploy Python source directly.
           No training, no MLflow. The code must define
           ``predict(payload: dict) -> dict``. Use for deterministic
           compute (scoring, FFT, KDE, transforms).

        2. **Trained model** (model_uri=): Deploy an MLflow model artifact.
           Uses KServe's built-in runtime for the given framework.
           Pass the model_uri from ml.train() result. The endpoint expects
           the model's engineered features as input.

        3. **Model-backed compute** (code= AND model_uri=): Deploy source
           that runs feature engineering and then calls the trained model.
           The platform loads the artifact and binds it to your module as
           ``model`` — do NOT load it yourself. Use this when the model was
           trained on features derived from raw data, so the endpoint can
           accept the raw data (or a dataset reference) and stay
           self-contained.

        At least one of ``code`` or ``model_uri`` must be provided.

        Instead of ``code``, ``code_uri`` with ``code_sha256`` redeploys
        predictor code an earlier deploy of this capability stored (its
        ``artifacts.code``). The files are hashed again and the deploy is
        refused unless they match ``code_sha256``; nothing is uploaded.

        The result's ``artifacts`` holds where the endpoint's ``code`` and
        ``model`` are served from (``uri``; nothing there is ever replaced),
        the code's ``sha256``, and the exact ``model_uri`` of the model.
    """),
)
async def deploy(
    ctx: Context,
    capability_name: str = Field(
        description="Identifier for this capability (drives endpoint naming)."
    ),
    input_schema: dict = Field(description="JSON Schema describing predict input."),
    output_schema: dict = Field(
        description=(
            "JSON Schema describing predict output as callers receive it. "
            "Registration rejects an endpoint whose smoke response violates it."
        )
    ),
    code: str | None = Field(
        default=None,
        description="Python source defining the predictor (stateless compute mode).",
    ),
    code_uri: str | None = Field(
        default=None,
        description=(
            "Instead of code: the artifacts.code.uri an earlier deploy of this "
            "capability in this workspace returned. Requires code_sha256."
        ),
    ),
    code_sha256: str | None = Field(
        default=None,
        description=(
            "The artifacts.code.sha256 recorded with code_uri. The stored files "
            "must still hash to it."
        ),
    ),
    model_uri: str | None = Field(
        default=None,
        description="MLflow model artifact URI (trained model mode).",
    ),
    model_name: str | None = Field(
        default=None,
        description="MLflow registered model name (from ml.train() result).",
    ),
    sample_input: dict | None = Field(
        default=None,
        description=(
            "Example payload for the register-time smoke test. "
            "Must be a valid input that produces a non-null response. "
            "Required for compute functions whose auto-generated sample "
            "would be invalid (e.g., arrays needing minimum length)."
        ),
    ),
    kind: str | None = Field(
        default=None,
        description="Transport kind: compute, tabular, tensor, text, or bytes. "
        "Defaults to 'compute' for code deployments, 'tabular' for model_uri.",
    ),
    framework: str = Field(
        default="sklearn",
        description="Model framework (sklearn, pytorch, xgboost, tensorflow). "
        "Only used with model_uri.",
    ),
    resources: dict | None = Field(
        default=None,
        description="Resource hints: {memory, cpu}.",
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        execution_id = getattr(tc.worker, "execution_id", None) or ""

        if code and code_uri:
            tc.raise_error(
                "Pass either 'code' or 'code_uri', not both.",
                ErrorCode.VALIDATION_ERROR,
            )
        if bool(code_uri) != bool(code_sha256):
            tc.raise_error(
                "'code_uri' and 'code_sha256' are passed together: the stored "
                "code is deployed only once it hashes to the recorded digest.",
                ErrorCode.VALIDATION_ERROR,
            )
        has_code = bool(code or code_uri)

        # ml.train registers its artifact under the capability's scoped model
        # name, so a code-only deploy under that name would serve a predictor
        # other than the trained model, with no provenance back to the run.
        # Checked before the attempt counter: a rejected deploy creates nothing.
        if has_code and not model_uri:
            scoped_model = scope_model(capability_name, workspace_id)
            trained = await tc.mlflow.get_registered_model(scoped_model)
            if trained and trained.latest_versions:
                tc.raise_error(
                    f"Capability '{capability_name}' already has a trained model "
                    f"registered ({scoped_model}). Deploy that artifact: pass "
                    f"the model_uri its training job's status returned "
                    f"(models:/{scoped_model}/<version>) — alone, or together "
                    f"with code= when the predictor must derive features or "
                    f"decode labels around the model (it is bound as the "
                    f"global `model`). A code-only predictor here would serve "
                    f"something other than the model you trained. A stateless "
                    f"capability that trains nothing needs its own "
                    f"capability_name.",
                    ErrorCode.QUERY_ERROR,
                )

        if execution_id:
            _deploy_attempts[execution_id] = _deploy_attempts.get(execution_id, 0) + 1
            _deploy_attempts.move_to_end(execution_id)
            while len(_deploy_attempts) > _MAX_TRACKED:
                _deploy_attempts.popitem(last=False)
            if _deploy_attempts[execution_id] > MAX_DEPLOY_ATTEMPTS:
                tc.raise_error(
                    f"Deploy retry limit reached ({MAX_DEPLOY_ATTEMPTS} attempts). "
                    f"Failing build to prevent resource exhaustion. "
                    f"Check cluster capacity and resolve scheduling issues before retrying.",
                    ErrorCode.INVOCATION_ERROR,
                )

        if not has_code and not model_uri:
            tc.raise_error(
                "Provide 'code' (stateless compute), 'model_uri' (trained "
                "model), or both (model-backed compute: your code runs "
                "feature engineering and calls the model).",
                ErrorCode.QUERY_ERROR,
            )

        # `code` decides the runtime: anything with agent-authored source runs
        # on our predictor image, with or without a model bound to it. Only a
        # bare model_uri goes to a KServe built-in framework runtime.
        resolved_kind = kind or ("compute" if has_code else "tabular")

        try:
            endpoint_name = endpoint_name_for(capability_name)
        except ValueError as e:
            tc.raise_error(str(e), ErrorCode.QUERY_ERROR)

        raw_resources = resources or {}

        # Reported model name: the code-only path has no registered model, so it
        # stands as passed (or falls back to endpoint_name below); both
        # model_uri paths override it with the name the registry confirmed.
        resolved_model_name = model_name
        # What the endpoint serves: "code" (the predictor source) and "model".
        artifacts: dict[str, ServedArtifact] = {}

        if has_code:
            if code_uri:
                artifacts["code"] = await _verified_code(
                    tc, code_uri, code_sha256, workspace_id, capability_name
                )
            else:
                # Counted in the UTF-8 bytes stored, the unit verify_predictor_code
                # refuses on, so code that deploys can always be deployed again.
                code_bytes = len(code.encode("utf-8"))
                if code_bytes > MAX_CODE_BYTES:
                    tc.raise_error(
                        f"Predictor code too large ({code_bytes} bytes). "
                        f"Max {MAX_CODE_BYTES} bytes.",
                        ErrorCode.QUERY_ERROR,
                    )

                error = validate_predict_symbol(code)
                if error:
                    tc.raise_error(error, ErrorCode.QUERY_ERROR)

                artifacts["code"] = await upload_predictor_code(
                    tc.s3_session,
                    code,
                    bucket=config.s3_bucket,
                    predictor_s3_prefix=config.predictor_s3_prefix,
                    workspace_id=workspace_id,
                    capability_name=capability_name,
                )
            storage_uri = artifacts["code"].uri
            logger.info(
                f"Serving predictor source from {storage_uri}",
                capability_name=capability_name,
                reused=bool(code_uri),
            )

            # Model-backed compute: resolve the artifact now so a bad
            # model_uri fails here with a structured error, rather than
            # crash-looping the predictor at startup. Same resolver the raw
            # model_uri path uses — it guarantees an s3:// URI that is
            # non-empty and inside this workspace.
            model_env: dict[str, str] = {}
            if model_uri:
                artifact = await resolve_model_uri(
                    model_uri,
                    workspace_id=workspace_id,
                    mlflow=tc.mlflow,
                    s3_session=tc.s3_session,
                )
                # Stage the artifact into the prefix the predictor role can
                # read. The pod runs user-supplied code, so it uses the scoped
                # fangorn-predictor role whose s3:GetObject covers only
                # predictor artifacts — not MLflow's prefix. Pointing it
                # straight at artifact.s3_uri deploys an endpoint that
                # crash-loops on a 403 the pod cannot do anything about.
                try:
                    served_uri = await stage_model_for_predictor(
                        tc.s3_session,
                        artifact.s3_uri,
                        bucket=config.s3_bucket,
                        prefix=staged_model_prefix(
                            config.predictor_s3_prefix,
                            workspace_id,
                            capability_name,
                            artifact.s3_uri,
                        ),
                    )
                except Exception as e:
                    logger.exception(f"Could not stage model artifact: {e}")
                    tc.raise_error(
                        f"Could not stage model artifact {artifact.s3_uri} for "
                        f"serving: {e}",
                        ErrorCode.INVOCATION_ERROR,
                    )
                artifacts["model"] = ServedArtifact(
                    uri=served_uri, model_uri=exact_model_uri(artifact)
                )
                model_env["FANGORN_MODEL_URI"] = served_uri
                resolved_model_name = model_name or artifact.registered_name
                logger.info(
                    f"Model-backed compute: {model_uri} → {served_uri}",
                    capability_name=capability_name,
                    registered_name=artifact.registered_name,
                    version=artifact.version,
                    source_artifact=artifact.s3_uri,
                )

            # Bounds what a request-supplied dataset location may point at.
            # Built with the same formatter the capabilities server's gate
            # uses, so the two halves of this boundary cannot diverge; and
            # OMITTED rather than interpolated when no bucket is configured,
            # because "s3:///xylem/<ws>" is a truthy string that would reject
            # everything while looking correctly configured.
            data_prefix = format_workspace_data_prefix(
                config.s3_bucket, config.s3_prefix, workspace_id
            )
            if data_prefix is None:
                logger.warning(
                    "No s3_bucket configured — deploying without "
                    "FANGORN_WORKSPACE_PREFIX; the predictor will refuse "
                    "request-supplied dataset locations.",
                    capability_name=capability_name,
                )

            res = {
                "requests": {
                    "memory": raw_resources.get("memory", "1Gi"),
                    "cpu": raw_resources.get("cpu", "500m"),
                },
                "limits": {
                    "memory": raw_resources.get(
                        "memory_limit", raw_resources.get("memory", "2Gi")
                    ),
                    "cpu": raw_resources.get(
                        "cpu_limit", raw_resources.get("cpu", "2")
                    ),
                },
            }

            try:
                await tc.kserve.create_inference_service(
                    name=endpoint_name,
                    model_uri=storage_uri,
                    framework="custom",
                    runtime_image=config.predictor_image,
                    resources=res,
                    workspace_id=workspace_id,
                    annotations={
                        "fangorn.deploy/capability-name": capability_name,
                        "fangorn.deploy/kind": resolved_kind,
                        **_served_model_annotation(artifacts),
                    },
                    command=["python", "-m", "predictor"],
                    extra_env={
                        "MODEL_NAME": endpoint_name,
                        # The predictor pod carries workspace AWS credentials,
                        # so without this an arbitrary location in the request
                        # body reads anything those creds reach. The
                        # capabilities server validates first; the harness
                        # re-checks against this because the endpoint is also
                        # reachable in-cluster.
                        **(
                            {"FANGORN_WORKSPACE_PREFIX": data_prefix}
                            if data_prefix
                            else {}
                        ),
                        **model_env,
                    },
                    service_account_name=config.predictor_service_account,
                    env_from=tc.env_from,
                )
            except Exception as e:
                logger.exception(f"Deploy failed: {e}")
                tc.raise_error(f"Deploy failed: {e}", ErrorCode.INVOCATION_ERROR)
        else:
            # Resolve the agent-supplied model_uri into a typed artifact
            # whose s3_uri KServe can actually load. resolve_model_uri
            # raises a structured tool error on any failure (404, wrong
            # workspace, unknown scheme, non-S3 artifact, or a prefix with
            # no MLmodel in it); on success it returns an artifact whose
            # s3_uri starts with s3:// AND is verified non-empty — the
            # two things KServe's storage-initializer needs to avoid
            # crash-looping the predictor.
            artifact = await resolve_model_uri(
                model_uri,
                workspace_id=workspace_id,
                mlflow=tc.mlflow,
                s3_session=tc.s3_session,
            )
            resolved_uri = artifact.s3_uri
            logger.info(
                f"Resolved model URI: {model_uri} → {resolved_uri}",
                capability_name=capability_name,
                registered_name=artifact.registered_name,
                version=artifact.version,
            )
            # KServe's built-in servers crash on MLflow's example JSONs; serve
            # a copy without them when the artifact has any.
            try:
                served_uri = await prepare_serving_uri(tc.s3_session, resolved_uri)
            except Exception as e:
                logger.exception(f"Could not prepare model artifact: {e}")
                tc.raise_error(
                    f"Could not prepare model artifact {resolved_uri} for serving: {e}",
                    ErrorCode.INVOCATION_ERROR,
                )
            # The framework is recorded so the model can be deployed again on
            # the same runtime (a capability rollback does).
            artifacts["model"] = ServedArtifact(
                uri=served_uri,
                model_uri=exact_model_uri(artifact),
                framework=framework,
            )

            # Prefer the name MLflow resolved over the agent-typed URI: it is the
            # validated registered name with a concrete version, and the register
            # step keys off model_name.
            resolved_model_name = model_name or artifact.registered_name

            res = {
                "requests": {
                    "memory": raw_resources.get("memory", "1Gi"),
                    "cpu": raw_resources.get("cpu", "500m"),
                },
                "limits": {
                    "memory": raw_resources.get(
                        "memory_limit", raw_resources.get("memory", "2Gi")
                    ),
                    "cpu": raw_resources.get(
                        "cpu_limit", raw_resources.get("cpu", "2")
                    ),
                },
            }

            try:
                await tc.kserve.create_inference_service(
                    name=endpoint_name,
                    model_uri=served_uri,
                    framework=framework,
                    resources=res,
                    workspace_id=workspace_id,
                    annotations={
                        "fangorn.deploy/capability-name": capability_name,
                        "fangorn.deploy/kind": resolved_kind,
                        **_served_model_annotation(artifacts),
                    },
                    env_from=tc.env_from,
                )
            except Exception as e:
                logger.exception(f"Deploy failed: {e}")
                tc.raise_error(f"Deploy failed: {e}", ErrorCode.INVOCATION_ERROR)

        if has_code and model_uri:
            mode = "model-backed compute"
        elif has_code:
            mode = "stateless compute"
        else:
            mode = "trained model"

        response_data = {
            "capability_name": capability_name,
            "endpoint_name": endpoint_name,
            "model_name": resolved_model_name or endpoint_name,
            "input_schema": input_schema,
            "output_schema": output_schema,
            "kind": resolved_kind,
            "mode": mode,
            "status": "deployed",
        }
        if model_uri:
            response_data["model_uri"] = model_uri
        if sample_input is not None:
            response_data["sample_input"] = sample_input
        response_data["artifacts"] = {
            role: served.model_dump(exclude_none=True)
            for role, served in artifacts.items()
        }

        lines = [
            json.dumps(response_data),
            "",
            "# Endpoint Deployed",
            "",
            f"**Endpoint:** {endpoint_name}",
            f"**Capability:** {capability_name}",
            f"**Kind:** {resolved_kind}",
            f"**Mode:** {mode}",
            "",
            "Pass this result to `ml.register_endpoint()` to make it invokable.",
        ]
        return tc.text_response("\n".join(lines))


def _served_model_annotation(artifacts: dict[str, ServedArtifact]) -> dict[str, str]:
    """The annotation naming the exact model ``artifacts`` serves, if any."""
    model = artifacts.get("model")
    if model is None or not model.model_uri:
        return {}
    return {SERVED_MODEL_ANNOTATION: model.model_uri}


async def _verified_code(
    tc: MlopsToolContext,
    code_uri: str,
    code_sha256: str,
    workspace_id: str,
    capability_name: str,
) -> ServedArtifact:
    """The stored predictor code at ``code_uri``, once it hashes to ``code_sha256``.

    Raises the tool error when the code is not this capability's in this
    workspace, has changed, or cannot be read.
    """
    try:
        return await verify_predictor_code(
            tc.s3_session,
            code_uri,
            code_sha256,
            bucket=config.s3_bucket,
            predictor_s3_prefix=config.predictor_s3_prefix,
            workspace_id=workspace_id,
            capability_name=capability_name,
        )
    except PredictorCodeRefusedError as e:
        logger.warning(
            f"Refused stored predictor code: {e}",
            capability_name=capability_name,
            code_uri=code_uri,
        )
        tc.raise_error(str(e), ErrorCode.VALIDATION_ERROR)
    except Exception as e:
        logger.exception(f"Could not read stored predictor code: {e}")
        tc.raise_error(
            f"Could not read the predictor code at {code_uri}: {e}",
            ErrorCode.INVOCATION_ERROR,
        )

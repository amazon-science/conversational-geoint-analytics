"""Tests for the deploy_registered_model tool's signature guard.

A trained model logged WITHOUT an MLflow signature yields an empty input
schema; deploying it would register a capability with no features that 500s on
every invocation ("no features to predict on"). The tool must fail the deploy
with an actionable message instead.
"""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")


def _tc_through_deploy(workspace_id: str = "ws-1") -> AsyncMock:
    """A tool-context mock wired far enough to reach the signature guard:
    model lookup + resolve + create_inference_service all succeed."""
    tc = AsyncMock()
    tc.workspace_id = workspace_id
    tc.env_from = []
    tc.service_account = "sa"
    tc.worker = MagicMock(execution_id="exec-1")
    tc.mlflow.get_latest_versions = AsyncMock(
        return_value=[MagicMock(version="1", run_id="run-1")]
    )
    tc.mlflow.get_run = AsyncMock(return_value=MagicMock(data=MagicMock(params={})))
    tc.kserve.create_inference_service = AsyncMock()
    # raise_error must actually raise so the guard short-circuits.
    tc.raise_error = MagicMock(side_effect=RuntimeError("guard fired"))
    return tc


class TestSignatureGuard:
    @pytest.mark.asyncio
    async def test_empty_signature_fails_deploy_with_actionable_message(self):
        from fangorn.roots.mlops.training.tools.deploy_registered_model import (
            deploy_registered_model,
        )

        tc = _tc_through_deploy()

        with (
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.tool_scope"
            ) as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.resolve_model_uri",
                AsyncMock(return_value=MagicMock(s3_uri="s3://b/model")),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.prepare_serving_uri",
                AsyncMock(return_value="s3://b/model"),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.schemas_for_model",
                AsyncMock(return_value=({}, {})),  # no signature → empty schema
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(RuntimeError, match="guard fired"):
                await deploy_registered_model(
                    MagicMock(),
                    model_name="weather_clf",
                    version="",
                    framework="sklearn",
                    resources="{}",
                    endpoint_name="",
                )

        # The guard fired with an actionable, signature-naming message.
        msg = tc.raise_error.call_args[0][0]
        assert "no input signature" in msg
        assert "infer_signature" in msg

    @pytest.mark.asyncio
    async def test_schema_with_properties_passes_guard(self):
        """A proper signature (non-empty properties) does NOT trip the guard."""
        from fangorn.roots.mlops.training.tools.deploy_registered_model import (
            deploy_registered_model,
        )

        tc = _tc_through_deploy()
        tc.text_response = lambda text: [MagicMock(text=text)]

        good_schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        with (
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.tool_scope"
            ) as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.resolve_model_uri",
                AsyncMock(return_value=MagicMock(s3_uri="s3://b/model")),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.prepare_serving_uri",
                AsyncMock(return_value="s3://b/model"),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.schemas_for_model",
                AsyncMock(return_value=(good_schema, {})),
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            await deploy_registered_model(
                MagicMock(),
                model_name="weather_clf",
                version="",
                framework="sklearn",
                resources="{}",
                endpoint_name="",
            )

        # Guard did NOT fire (raise_error never called for the signature reason).
        assert tc.raise_error.call_count == 0

    @pytest.mark.asyncio
    async def test_prepared_serving_uri_reaches_kserve(self):
        """KServe must be handed the PREPARED serving_uri, not the raw model_uri.

        prepare_serving_uri returns a clean sibling prefix (excluding MLflow's
        example JSONs that crash xgbserver); the deploy must pass THAT to
        create_inference_service. Patch it to a distinct value so a regression
        that reverted to model_uri=model_uri (bypassing the clean-artifact prep)
        fails here — the existing guard cases patched it to the same value as
        resolve_model_uri, so the substitution was invisible.
        """
        from fangorn.roots.mlops.training.tools.deploy_registered_model import (
            deploy_registered_model,
        )

        tc = _tc_through_deploy()
        tc.text_response = lambda text: [MagicMock(text=text)]

        good_schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        # Distinct from resolve_model_uri's s3://b/model.
        prepared = "s3://b/model/serving/kserve"
        with (
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.tool_scope"
            ) as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.resolve_model_uri",
                AsyncMock(return_value=MagicMock(s3_uri="s3://b/model")),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.prepare_serving_uri",
                AsyncMock(return_value=prepared),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.schemas_for_model",
                AsyncMock(return_value=(good_schema, {})),
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await deploy_registered_model(
                MagicMock(),
                model_name="weather_clf",
                version="",
                framework="sklearn",
                resources="{}",
                endpoint_name="",
            )

        # The endpoint was created against the PREPARED uri, not the raw model uri.
        assert tc.kserve.create_inference_service.await_count == 1
        assert (
            tc.kserve.create_inference_service.await_args.kwargs["model_uri"]
            == prepared
        )
        response = json.loads(result[0].text.split("\n", 1)[0])
        assert response["artifacts"] == {
            "model": {"uri": prepared, "model_uri": "models:/ws-1__weather_clf/1"}
        }
        # Schema is still inferred from the ORIGINAL model_uri (the examples the
        # prepared dir drops live only in the original), so the guard sees the
        # real signature and does not fire.
        assert tc.raise_error.call_count == 0

    @pytest.mark.asyncio
    async def test_an_artifact_that_cannot_be_prepared_fails_the_deploy(self):
        """Serving the original URI instead would crash-loop the predictor on
        the example files the clean copy leaves out."""
        from fangorn.heartwood.exceptions import ErrorCode
        from fangorn.roots.mlops.training.tools.deploy_registered_model import (
            deploy_registered_model,
        )

        tc = _tc_through_deploy()
        with (
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.tool_scope"
            ) as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.resolve_model_uri",
                AsyncMock(return_value=MagicMock(s3_uri="s3://b/model")),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy_registered_model.prepare_serving_uri",
                AsyncMock(side_effect=ValueError("No model files found")),
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(RuntimeError, match="guard fired"):
                await deploy_registered_model(
                    MagicMock(),
                    model_name="weather_clf",
                    version="",
                    framework="sklearn",
                    resources="{}",
                    endpoint_name="",
                )

        message, code = tc.raise_error.call_args[0]
        assert "Could not prepare model artifact s3://b/model" in message
        assert code == ErrorCode.INVOCATION_ERROR
        tc.kserve.create_inference_service.assert_not_awaited()

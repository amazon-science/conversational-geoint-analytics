"""Unit tests for the Deploy tool: AST validation and the three deploy modes."""

import hashlib
import json
import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.models.registry import ModelVersion, RegisteredModel
from fangorn.roots.mlops.training.services.predictor_artifact import staged_model_prefix
from fangorn.roots.mlops.training.validation import validate_predict_symbol

from ._fake_s3 import FakeS3

os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")


class TestValidatePredictSymbol:
    def test_accepts_function(self):
        assert (
            validate_predict_symbol("def predict(payload):\n    return payload") is None
        )

    def test_accepts_async_function(self):
        assert (
            validate_predict_symbol("async def predict(payload):\n    return payload")
            is None
        )

    def test_accepts_class_with_predict(self):
        code = """
class Scorer:
    def predict(self, payload):
        return {"score": 1.0}
"""
        assert validate_predict_symbol(code) is None

    def test_accepts_class_with_async_predict(self):
        code = """
class Scorer:
    async def predict(self, payload):
        return {"score": 1.0}
"""
        assert validate_predict_symbol(code) is None

    def test_rejects_code_without_predict(self):
        result = validate_predict_symbol("def helper(x):\n    return x * 2")
        assert result is not None
        assert "predict" in result

    def test_rejects_syntax_error(self):
        result = validate_predict_symbol("def predict(payload\n    return")
        assert result is not None
        assert "Syntax error" in result

    def test_accepts_nested_predict_in_class(self):
        code = """
class KDEModel:
    def __init__(self):
        self.fitted = False

    def predict(self, payload):
        return {"density": 0.5}
"""
        assert validate_predict_symbol(code) is None

    def test_rejects_predict_in_nested_function(self):
        code = """
def wrapper():
    def predict(p):
        return p
"""
        result = validate_predict_symbol(code)
        assert result is not None

    def test_rejects_mlflow_import_in_compute_predictor(self):
        # The lightweight compute image has no mlflow — a predictor that loads
        # a trained model belongs on the model_uri path, not code=. Catch it at
        # deploy instead of letting the endpoint CrashLoop.
        code = (
            "import mlflow\n"
            "model = mlflow.xgboost.load_model('models:/m/1')\n"
            "def predict(payload):\n    return {'p': 1}"
        )
        result = validate_predict_symbol(code)
        assert result is not None
        assert "mlflow" in result
        assert "model_uri" in result

    def test_rejects_from_import_of_unavailable_lib(self):
        code = "from xgboost import XGBClassifier\ndef predict(p):\n    return p"
        result = validate_predict_symbol(code)
        assert result is not None
        assert "xgboost" in result

    def test_allows_available_compute_imports(self):
        # numpy/scipy/pandas/sklearn and fangorn.roots.geospatial.science ARE in
        # the compute image.
        code = (
            "import numpy as np\n"
            "import pandas as pd\n"
            "from sklearn.preprocessing import StandardScaler\n"
            "from fangorn.roots.geospatial.science import haversine\n"
            "def predict(payload):\n    return {'ok': True}"
        )
        assert validate_predict_symbol(code) is None

    @pytest.mark.parametrize(
        "statement",
        [
            "import fangorn.roots.text.science",
            "from fangorn.roots.geospatial.science.features import h3_features",
        ],
    )
    def test_allows_any_domain_science_library(self, statement):
        """The builder names no domain: a science library is allowed by its
        place in the namespace, so a new domain's library needs no change
        here."""
        code = f"{statement}\ndef predict(p):\n    return p"
        assert validate_predict_symbol(code) is None

    @pytest.mark.parametrize(
        "statement",
        [
            "import fangorn.heartwood",
            "from fangorn.roots.mlops.training import validation",
            "from fangorn.roots.geospatial.spatial_analytics import tools",
            "from fangorn.roots.geospatial.sciences import x",
            "import fangorn",
        ],
    )
    def test_rejects_first_party_packages_the_runtime_lacks(self, statement):
        """The compute image holds no Fangorn package but the science
        libraries; importing another crashes the endpoint on startup."""
        code = f"{statement}\ndef predict(p):\n    return p"
        result = validate_predict_symbol(code)
        assert result is not None
        assert "fangorn.roots.<domain>.science" in result


PREDICTOR_CODE = (
    "import pandas as pd\n"
    "def engineer_features(df):\n"
    "    return df.groupby('track_id').agg(speed_mean=('speed', 'mean'))\n"
    "def predict(payload):\n"
    "    raw = read_dataset(payload['dataset'])\n"
    "    return {'predictions': model.predict(engineer_features(raw)).tolist()}\n"
)


# Where resolve_model_uri lands: MLflow's own prefix, which the scoped
# fangorn-predictor role cannot read. Deploy must stage a copy out of here.
MODEL_ARTIFACT_PREFIX = "mlflow/1/models/m-abc/artifacts"
MODEL_ARTIFACT_URI = f"s3://test-bucket/{MODEL_ARTIFACT_PREFIX}"


def _tool_context(workspace_id: str = "ws-1") -> AsyncMock:
    """A tool context wired far enough for a deploy to reach KServe."""
    tc = AsyncMock()
    tc.workspace_id = workspace_id
    tc.env_from = []
    # Fresh execution id per context so the retry cap doesn't leak between
    # tests (_deploy_attempts is module-level state keyed on it). Not id(tc):
    # CPython reuses an id once the earlier context is collected, so a later
    # test could inherit another test's spent attempts.
    tc.worker = MagicMock(execution_id=f"exec-{uuid.uuid4().hex}")
    tc.kserve.create_inference_service = AsyncMock()
    # No trained model under the capability's name unless a test registers one.
    tc.mlflow.get_registered_model = AsyncMock(return_value=None)
    tc.raise_error = MagicMock(side_effect=RuntimeError("tool error"))
    tc.text_response = MagicMock(side_effect=lambda text: [text])

    # A model-backed deploy hashes the resolved artifact and stages a copy into
    # the predictor-readable prefix; a code deploy uploads its source.
    tc.s3_session = FakeS3({("test-bucket", f"{MODEL_ARTIFACT_PREFIX}/MLmodel"): b"m"})
    return tc


async def _run_deploy(tc: AsyncMock, **kwargs) -> list:
    """Invoke the deploy tool against a mocked tool scope.

    Every optional parameter is passed explicitly: calling the undecorated
    function bypasses FastMCP, so a ``Field(default=...)`` arrives as a
    ``FieldInfo`` object rather than its default.
    """
    from fangorn.roots.mlops.training.tools.deploy import deploy

    defaults = {
        "code": None,
        "code_uri": None,
        "code_sha256": None,
        "model_uri": None,
        "model_name": None,
        "sample_input": None,
        "kind": None,
        "framework": "sklearn",
        "resources": None,
    }
    kwargs = {**defaults, **kwargs}

    with (
        patch("fangorn.roots.mlops.training.tools.deploy.tool_scope") as mock_scope,
        patch(
            "fangorn.roots.mlops.training.tools.deploy.resolve_model_uri",
            AsyncMock(
                return_value=MagicMock(
                    s3_uri=MODEL_ARTIFACT_URI,
                    registered_name="m",
                    version="1",
                )
            ),
        ),
    ):
        mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)
        return await deploy(
            ctx=MagicMock(),
            capability_name=kwargs.pop("capability_name", "vessel-behavior"),
            input_schema=kwargs.pop(
                "input_schema", {"properties": {"dataset": {"type": "object"}}}
            ),
            output_schema=kwargs.pop("output_schema", {"type": "object"}),
            **kwargs,
        )


def _sha256sum_digest(files: dict[str, bytes]) -> str:
    """SHA-256 of the files' `sha256sum` listing, sorted by path."""
    listing = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n"
        for path, data in sorted(files.items())
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def _isvc_kwargs(tc: AsyncMock) -> dict:
    return tc.kserve.create_inference_service.await_args.kwargs


def _response_json(result: list) -> dict:
    return json.loads(str(result[0]).split("\n", 1)[0])


class TestDeployModes:
    """code / model_uri / both — the three shapes deploy must accept.

    Model-backed compute (both) is what lets a capability ship its feature
    engineering with its model; before it, a model trained on engineered
    features could only be deployed bare, and no caller could invoke it.
    """

    @pytest.mark.asyncio
    async def test_requires_code_or_model_uri(self):
        tc = _tool_context()
        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc)
        message = tc.raise_error.call_args.args[0]
        assert "code" in message and "model_uri" in message

    @pytest.mark.asyncio
    async def test_stateless_compute_sets_no_model_env(self):
        tc = _tool_context()
        code = "def predict(p):\n    return p"
        result = await _run_deploy(tc, code=code)
        env = _isvc_kwargs(tc)["extra_env"]
        assert "FANGORN_MODEL_URI" not in env
        assert _response_json(result)["mode"] == "stateless compute"
        digest = _sha256sum_digest({"predictor.py": code.encode()})
        assert _response_json(result)["artifacts"] == {
            "code": {
                "uri": f"s3://test-bucket/predictors/ws-1/vessel-behavior/{digest}",
                "sha256": digest,
            }
        }

    @pytest.mark.asyncio
    async def test_code_is_measured_in_the_utf8_bytes_it_is_stored_as(self):
        """Stored code is refused on rollback above MAX_CODE_BYTES, so deploy
        must refuse in the same unit: ``°`` is one character but two bytes."""
        from fangorn.roots.mlops.training.services.predictor_artifact import (
            MAX_CODE_BYTES,
        )

        tc = _tool_context()
        code = "def predict(p):\n    return p\n# " + "°" * (MAX_CODE_BYTES // 2)
        assert len(code) < MAX_CODE_BYTES < len(code.encode("utf-8"))

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, code=code)

        assert "too large" in tc.raise_error.call_args.args[0]
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_model_backed_compute_runs_on_the_predictor_image(self):
        """Both args: agent source on our image, with the artifact bound.

        The old XOR check rejected this combination outright, which is why
        the deployed endpoint could never carry its own preprocessing.
        """
        tc = _tool_context()
        result = await _run_deploy(
            tc, code=PREDICTOR_CODE, model_uri="models:/vessel/1"
        )
        kwargs = _isvc_kwargs(tc)
        # The predictor image runs the agent's source, not a framework runtime.
        assert kwargs["framework"] == "custom"
        assert kwargs["command"] == ["python", "-m", "predictor"]
        artifacts = _response_json(result)["artifacts"]
        # STORAGE_URI points at the uploaded source; the model arrives by env.
        assert kwargs["model_uri"] == artifacts["code"]["uri"]
        assert kwargs["model_uri"].startswith(
            "s3://test-bucket/predictors/ws-1/vessel-behavior/"
        )
        # NOT the MLflow URI: the pod's scoped role has s3:GetObject only under
        # the predictor prefix, so serving the artifact where MLflow wrote it
        # crash-loops the predictor on a 403 it cannot resolve.
        assert kwargs["extra_env"]["FANGORN_MODEL_URI"] == artifacts["model"]["uri"]
        assert artifacts["model"] == {
            "uri": "s3://test-bucket/"
            + staged_model_prefix(
                "predictors", "ws-1", "vessel-behavior", MODEL_ARTIFACT_URI
            ),
            "model_uri": "models:/m/1",
        }
        assert _response_json(result)["mode"] == "model-backed compute"

    @pytest.mark.asyncio
    async def test_model_backed_compute_stages_the_artifact_it_serves(self):
        """The staged prefix must actually receive the objects it points at.

        An env var naming a prefix nothing was copied to is the same crash-loop
        with a different error, so the copy and the env var are asserted
        together.
        """
        tc = _tool_context()
        await _run_deploy(tc, code=PREDICTOR_CODE, model_uri="models:/vessel/1")

        served = _isvc_kwargs(tc)["extra_env"]["FANGORN_MODEL_URI"]
        staged = served.removeprefix("s3://test-bucket/")
        assert tc.s3_session.objects[("test-bucket", f"{staged}/MLmodel")] == b"m"

    @pytest.mark.asyncio
    async def test_a_failed_staging_fails_the_deploy(self):
        """Deploying anyway would ship an endpoint that cannot load its model."""
        tc = _tool_context()
        tc.s3_session.copy_object = AsyncMock(
            side_effect=ClientError({"Error": {"Code": "AccessDenied"}}, "CopyObject")
        )

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, code=PREDICTOR_CODE, model_uri="models:/vessel/1")

        message = tc.raise_error.call_args.args[0]
        assert "stage model artifact" in message
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_model_backed_compute_resolves_the_uri_before_deploying(self):
        """A bad model_uri must fail here, not crash-loop the predictor."""
        tc = _tool_context()
        from fangorn.roots.mlops.training.tools.deploy import deploy

        with (
            patch("fangorn.roots.mlops.training.tools.deploy.tool_scope") as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.deploy.resolve_model_uri",
                AsyncMock(side_effect=RuntimeError("no such model")),
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)
            with pytest.raises(RuntimeError, match="no such model"):
                await deploy(
                    ctx=MagicMock(),
                    capability_name="vessel-behavior",
                    input_schema={"properties": {"dataset": {"type": "object"}}},
                    output_schema={"type": "object"},
                    code=PREDICTOR_CODE,
                    code_uri=None,
                    code_sha256=None,
                    model_uri="models:/nope/1",
                    model_name=None,
                    sample_input=None,
                    kind=None,
                    framework="sklearn",
                    resources=None,
                )
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_bare_model_uri_uses_a_builtin_framework_runtime(self):
        tc = _tool_context()
        result = await _run_deploy(
            tc,
            model_uri="models:/vessel/1",
            input_schema={"properties": {"speed": {"type": "number"}}},
        )
        kwargs = _isvc_kwargs(tc)
        assert kwargs["framework"] == "sklearn"
        assert "runtime_image" not in kwargs  # built-in runtime, not our image
        assert _response_json(result)["mode"] == "trained model"
        # A clean artifact is served where MLflow wrote it, unread.
        assert kwargs["model_uri"] == MODEL_ARTIFACT_URI
        assert _response_json(result)["artifacts"] == {
            "model": {
                "uri": MODEL_ARTIFACT_URI,
                "model_uri": "models:/m/1",
                "framework": "sklearn",
            }
        }
        assert not tc.s3_session.writes
        assert not tc.s3_session.reads

    @pytest.mark.asyncio
    async def test_a_bare_model_is_served_without_mlflows_example_files(self):
        """KServe's built-in servers glob the model dir and crash on the example
        JSONs, so they get the clean copy DeployRegisteredModel serves too."""
        tc = _tool_context()
        tc.s3_session.objects[
            ("test-bucket", f"{MODEL_ARTIFACT_PREFIX}/input_example.json")
        ] = b"{}"

        result = await _run_deploy(tc, model_uri="models:/vessel/1")

        clean = f"{MODEL_ARTIFACT_URI}/serving/kserve"
        assert _isvc_kwargs(tc)["model_uri"] == clean
        assert _response_json(result)["artifacts"]["model"]["uri"] == clean

    @pytest.mark.asyncio
    async def test_a_bare_model_that_cannot_be_prepared_fails_the_deploy(self):
        tc = _tool_context()
        tc.s3_session = FakeS3()

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, model_uri="models:/vessel/1")

        message, code = tc.raise_error.call_args.args
        assert f"Could not prepare model artifact {MODEL_ARTIFACT_URI}" in message
        assert code == ErrorCode.INVOCATION_ERROR
        tc.kserve.create_inference_service.assert_not_awaited()


def _stored_code(
    tc: AsyncMock, code: bytes = PREDICTOR_CODE.encode(), workspace: str = "ws-1"
) -> tuple[str, str]:
    """Store predictor code where an earlier deploy put it; its uri and digest."""
    digest = _sha256sum_digest({"predictor.py": code})
    prefix = f"predictors/{workspace}/vessel-behavior/{digest}"
    tc.s3_session.objects[("test-bucket", f"{prefix}/predictor.py")] = code
    return f"s3://test-bucket/{prefix}", digest


class TestDeployStoredCode:
    """code_uri redeploys recorded predictor code once it hashes to its digest."""

    @pytest.mark.asyncio
    async def test_matching_code_is_served_without_an_upload(self):
        tc = _tool_context()
        uri, digest = _stored_code(tc)

        result = await _run_deploy(
            tc, code_uri=uri, code_sha256=digest, model_uri="models:/vessel/1"
        )

        kwargs = _isvc_kwargs(tc)
        assert kwargs["model_uri"] == uri
        assert kwargs["framework"] == "custom"
        body = _response_json(result)
        assert body["mode"] == "model-backed compute"
        assert body["artifacts"]["code"] == {"uri": uri, "sha256": digest}
        assert body["artifacts"]["model"]["model_uri"] == "models:/m/1"
        assert not any("predictor.py" in key for key in tc.s3_session.written_keys())

    @pytest.mark.asyncio
    async def test_code_stored_under_the_other_separator_is_this_capabilitys(self):
        tc = _tool_context()
        uri, digest = _stored_code(tc)

        await _run_deploy(
            tc,
            capability_name="vessel_behavior",
            code_uri=uri,
            code_sha256=digest,
            model_uri="models:/vessel/1",
        )

        assert _isvc_kwargs(tc)["model_uri"] == uri

    @pytest.mark.asyncio
    async def test_code_changed_in_storage_is_refused(self):
        tc = _tool_context()
        uri, digest = _stored_code(tc)
        key = uri.removeprefix("s3://test-bucket/") + "/predictor.py"
        tc.s3_session.objects[("test-bucket", key)] = b"def predict(p):\n    1\n"

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(
                tc, code_uri=uri, code_sha256=digest, model_uri="models:/vessel/1"
            )

        message, code = tc.raise_error.call_args.args
        assert f"not the recorded {digest}" in message
        assert code == ErrorCode.VALIDATION_ERROR
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_digest_that_is_not_the_codes_is_refused(self):
        tc = _tool_context()
        uri, _digest = _stored_code(tc)

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(
                tc, code_uri=uri, code_sha256="0" * 64, model_uri="models:/vessel/1"
            )

        assert "not the recorded" in tc.raise_error.call_args.args[0]
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.parametrize(
        "uri",
        [
            "s3://test-bucket/predictors/ws-2/vessel-behavior/{digest}",
            "s3://test-bucket/predictors/ws-1/other-capability/{digest}",
            "s3://other-bucket/predictors/ws-1/vessel-behavior/{digest}",
            "s3://test-bucket/predictors/ws-1/vessel-behavior/x/{digest}",
            "https://test-bucket/predictors/ws-1/vessel-behavior/{digest}",
        ],
    )
    @pytest.mark.asyncio
    async def test_code_outside_this_capabilitys_predictors_is_refused(self, uri: str):
        tc = _tool_context()
        _stored_code(tc, workspace="ws-2")
        _own, digest = _stored_code(tc)

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(
                tc,
                code_uri=uri.format(digest=digest),
                code_sha256=digest,
                model_uri="models:/vessel/1",
            )

        message, code = tc.raise_error.call_args.args
        assert "is not predictor code of capability" in message
        assert code == ErrorCode.VALIDATION_ERROR
        assert not tc.s3_session.reads
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_code_and_code_uri_together_are_refused(self):
        tc = _tool_context()
        uri, digest = _stored_code(tc)

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, code=PREDICTOR_CODE, code_uri=uri, code_sha256=digest)

        assert "not both" in tc.raise_error.call_args.args[0]
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_code_uri_without_its_digest_is_refused(self):
        tc = _tool_context()
        uri, _digest = _stored_code(tc)

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, code_uri=uri, model_uri="models:/vessel/1")

        assert "code_sha256" in tc.raise_error.call_args.args[0]
        tc.kserve.create_inference_service.assert_not_awaited()


def _trained(name: str = "ws-1__vessel-behavior") -> RegisteredModel:
    return RegisteredModel(
        name=name, latest_versions=[ModelVersion(name=name, version="1")]
    )


class TestCodeOnlyDeployOfATrainedCapability:
    """A capability ml.train produced must serve its trained artifact.

    Train registers under the capability's scoped model name; a code-only
    predictor under that name serves something else and loses provenance.
    """

    @pytest.mark.asyncio
    async def test_code_only_deploy_is_rejected_when_a_model_was_trained(self):
        tc = _tool_context()
        tc.mlflow.get_registered_model = AsyncMock(return_value=_trained())

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, code="def predict(p):\n    return p")

        tc.mlflow.get_registered_model.assert_awaited_once_with("ws-1__vessel-behavior")
        message = tc.raise_error.call_args.args[0]
        assert "(models:/ws-1__vessel-behavior/<version>)" in message
        tc.kserve.create_inference_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rejection_does_not_spend_a_deploy_attempt(self):
        from fangorn.roots.mlops.training.tools.deploy import _deploy_attempts

        tc = _tool_context()
        tc.mlflow.get_registered_model = AsyncMock(return_value=_trained())

        with pytest.raises(RuntimeError, match="tool error"):
            await _run_deploy(tc, code="def predict(p):\n    return p")

        assert tc.worker.execution_id not in _deploy_attempts

    @pytest.mark.asyncio
    async def test_registered_model_with_no_version_does_not_block(self):
        """Train creates the registry entry at submission, before any version."""
        tc = _tool_context()
        tc.mlflow.get_registered_model = AsyncMock(
            return_value=RegisteredModel(name="ws-1__vessel-behavior")
        )

        result = await _run_deploy(tc, code="def predict(p):\n    return p")

        assert _response_json(result)["mode"] == "stateless compute"

    @pytest.mark.asyncio
    async def test_model_backed_compute_of_a_trained_model_is_allowed(self):
        tc = _tool_context()
        tc.mlflow.get_registered_model = AsyncMock(return_value=_trained())

        result = await _run_deploy(
            tc, code=PREDICTOR_CODE, model_uri="models:/ws-1__vessel-behavior"
        )

        tc.mlflow.get_registered_model.assert_not_awaited()
        assert _response_json(result)["mode"] == "model-backed compute"

    @pytest.mark.asyncio
    async def test_model_backed_compute_reports_the_registered_model_name(self):
        """Provenance resolves through model_name, not the endpoint name."""
        tc = _tool_context()

        result = await _run_deploy(
            tc, code=PREDICTOR_CODE, model_uri="models:/ws-1__vessel-behavior"
        )

        # resolve_model_uri is patched to confirm registered_name="m".
        assert _response_json(result)["model_name"] == "m"


class TestWorkspacePrefixEnv:
    @pytest.mark.asyncio
    async def test_code_deploys_carry_the_workspace_read_boundary(self):
        """The pod holds workspace credentials, so it must be told its prefix.

        Without it the harness has nothing to validate a request-supplied
        dataset location against.
        """
        tc = _tool_context(workspace_id="ws-42")
        await _run_deploy(tc, code=PREDICTOR_CODE, model_uri="models:/vessel/1")
        prefix = _isvc_kwargs(tc)["extra_env"]["FANGORN_WORKSPACE_PREFIX"]
        assert prefix.startswith("s3://test-bucket/")
        assert prefix.endswith("/ws-42")


class TestEnvNamesMatchTheHarness:
    """deploy and the harness share these names across two container images.

    The predictor image copies only ``packages/roots/mlops/fangorn/roots/mlops/predictor/``, so the
    harness cannot import a shared constant from ``roots`` and the
    names are duplicated by necessity. This pins them together — a rename on
    one side would otherwise just stop being read, and the endpoint would
    serve without its model.
    """

    def test_model_uri_and_prefix_env_names_agree(self):
        from fangorn.roots.mlops.predictor.harness import (
            MODEL_URI_ENV,
            WORKSPACE_PREFIX_ENV,
        )

        source = (
            __import__("inspect")
            .getsource(
                __import__(
                    "fangorn.roots.mlops.training.tools.deploy", fromlist=["deploy"]
                )
            )
            .replace("'", '"')
        )
        assert f'"{MODEL_URI_ENV}"' in source
        assert f'"{WORKSPACE_PREFIX_ENV}"' in source

    def test_prefix_is_built_by_the_shared_formatter(self):
        """The VALUE has to agree too, not just the env name.

        Both gates once interpolated the same f-string independently, and drifted
        — the capabilities server read a per-server prefix that named no dataset
        location, so it rejected every legitimate handle. Requiring the shared
        formatter here means a future hand-rolled f-string fails this test.
        """
        source = (
            __import__("inspect")
            .getsource(
                __import__(
                    "fangorn.roots.mlops.training.tools.deploy", fromlist=["deploy"]
                )
            )
            .replace("'", '"')
        )
        assert "format_workspace_data_prefix(" in source
        assert "s3://{config.s3_bucket}/{config.s3_prefix}" not in source, (
            "deploy is hand-building the workspace prefix again; use "
            "fangorn.roots.core.storage.format_workspace_data_prefix so this gate "
            "and the capabilities server's cannot diverge."
        )


class TestDeployReportsRegisteredModelName:
    """deploy(model_uri=..., model_name=None) must report the registry-confirmed
    name from resolve_model_uri, not the endpoint name — the register step keys
    off model_name. Pins the model_uri + model_name=None path (the common case)."""

    @pytest.mark.asyncio
    async def test_model_uri_without_model_name_reports_registered_name(self):
        from fangorn.roots.mlops.training.tools.deploy import deploy

        tc = AsyncMock()
        tc.workspace_id = "ws-1"
        tc.env_from = []
        tc.worker = MagicMock(execution_id="exec-deploy-name")
        tc.kserve.create_inference_service = AsyncMock()
        tc.raise_error = MagicMock(side_effect=RuntimeError("guard should not fire"))
        tc.s3_session = FakeS3({("b", "model/MLmodel"): b"m"})
        captured: dict[str, str] = {}

        def _text_response(text: str) -> list:
            captured["text"] = text
            return [MagicMock(text=text)]

        tc.text_response = _text_response

        artifact = MagicMock(
            s3_uri="s3://b/model",
            registered_name="ws-1__weather_clf",
            version="1",
        )
        with (
            patch("fangorn.roots.mlops.training.tools.deploy.tool_scope") as mock_scope,
            patch(
                "fangorn.roots.mlops.training.tools.deploy.resolve_model_uri",
                AsyncMock(return_value=artifact),
            ),
            patch(
                "fangorn.roots.mlops.training.tools.deploy.endpoint_name_for",
                return_value="mlops-serve-weather-clf",
            ),
        ):
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            # Pass every Field-defaulted param explicitly: calling the tool
            # function directly (not via FastMCP) leaves unset defaults as
            # truthy Field objects, which would trip the code-xor-model_uri guard.
            await deploy(
                MagicMock(),
                capability_name="weather_clf",
                input_schema={
                    "type": "object",
                    "properties": {"x": {"type": "number"}},
                },
                output_schema={},
                code=None,
                code_uri=None,
                code_sha256=None,
                model_uri="models:/weather_clf/1",
                model_name=None,
                sample_input=None,
                kind=None,
                framework="sklearn",
                resources=None,
            )

        payload = json.loads(captured["text"].splitlines()[0])
        assert payload["model_name"] == "ws-1__weather_clf"
        assert payload["model_name"] != payload["endpoint_name"]


class TestServedModelAnnotation:
    """Deploy names the exact model an endpoint serves, so it can be checked."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", [None, PREDICTOR_CODE], ids=["bare", "with-code"])
    async def test_a_model_deploy_names_the_exact_model(self, code):
        from fangorn.roots.mlops.training.models.serving import SERVED_MODEL_ANNOTATION

        tc = _tool_context()

        await _run_deploy(tc, code=code, model_uri="models:/vessel/1")

        annotations = _isvc_kwargs(tc)["annotations"]
        assert annotations[SERVED_MODEL_ANNOTATION] == "models:/m/1"

"""Tests for KServeClient with mocked HTTP responses."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.mlops.training.clients.kserve_client import KServeClient


def _mock_isvc_response(
    name: str = "mlops-serve-test",
    status: str = "True",
    url: str = "http://mlops-serve-test.fangorn-mlops.svc.cluster.local",
) -> dict:
    return {
        "metadata": {
            "name": name,
            "namespace": "fangorn-mlops",
            "labels": {
                "app.kubernetes.io/managed-by": "fangorn-mlops",
                "fangorn.mlops/workspace-id": "ws-001",
                "fangorn.mlops/model-name": "test-model",
                "fangorn.mlops/model-version": "1",
            },
            "creationTimestamp": "2026-03-16T00:00:00Z",
        },
        "spec": {
            "predictor": {
                "model": {
                    "modelFormat": {"name": "sklearn"},
                    "storageUri": "s3://bucket/model",
                },
            },
        },
        "status": {
            "url": url,
            "conditions": [
                {"type": "Ready", "status": status},
            ],
        },
    }


def _http_recording_posts(pdb_outcome: int | Exception = 201) -> MagicMock:
    isvc = {"metadata": {"name": "mlops-serve-x", "uid": "uid-1"}}

    async def post(url: str, json: dict) -> httpx.Response:
        request = httpx.Request("POST", url)
        if "inferenceservices" in url:
            return httpx.Response(201, json=isvc, request=request)
        if isinstance(pdb_outcome, Exception):
            raise pdb_outcome
        return httpx.Response(pdb_outcome, json=json, request=request)

    http = MagicMock()
    http.post = AsyncMock(side_effect=post)
    return http


async def _create(client: KServeClient, runtime_image: str | None = None) -> dict:
    return await client.create_inference_service(
        name="mlops-serve-x",
        model_uri="s3://bucket/model",
        runtime_image=runtime_image,
        workspace_id="ws-A",
    )


def _resolved_max_unavailable(value: int | str, replicas: int) -> int:
    """Kubernetes' resolution of a rollout's maxUnavailable for ``replicas``.

    A percentage rounds down, and the result is capped at the replica count
    (``deploymentutil.MaxUnavailable``). Its one other rule, raising 0 to 1 when
    maxSurge is also 0, cannot apply: the predictor's maxSurge is 1.
    """
    if isinstance(value, str):
        resolved = int(value.rstrip("%")) * replicas // 100
    else:
        resolved = value
    return min(resolved, replicas)


class TestKServeClientParsing:
    def test_parse_ready_status(self):
        client = KServeClient(namespace="fangorn-mlops")
        data = _mock_isvc_response(status="True")
        endpoint = client._parse_status(data)

        assert endpoint.name == "mlops-serve-test"
        assert endpoint.status == "READY"
        assert endpoint.framework == "sklearn"
        assert endpoint.workspace_id == "ws-001"
        assert endpoint.url is not None

    def test_parse_failed_status(self):
        client = KServeClient(namespace="fangorn-mlops")
        data = _mock_isvc_response(status="False")
        endpoint = client._parse_status(data)

        assert endpoint.status == "FAILED"

    def test_parse_pending_status(self):
        client = KServeClient(namespace="fangorn-mlops")
        data = _mock_isvc_response(status="Unknown")
        endpoint = client._parse_status(data)

        assert endpoint.status == "PENDING"

    def test_parse_custom_container_framework(self):
        client = KServeClient(namespace="fangorn-mlops")
        data = _mock_isvc_response()
        del data["spec"]["predictor"]["model"]
        data["spec"]["predictor"]["containers"] = [
            {"name": "kserve-container", "image": "custom:latest"}
        ]
        endpoint = client._parse_status(data)

        assert endpoint.framework == "custom"

    def test_parse_model_metadata_from_annotations(self):
        client = KServeClient(namespace="fangorn-mlops")
        data = _mock_isvc_response()
        data["metadata"]["annotations"] = {
            "serving.kserve.io/deploymentMode": "RawDeployment",
            "fangorn.feature_columns": '["temp", "humidity"]',
            "fangorn.target_column": "flood_risk",
            "fangorn.execution_id": "exec-123",
        }
        endpoint = client._parse_status(data)

        assert endpoint.model_metadata == {
            "fangorn.feature_columns": '["temp", "humidity"]',
            "fangorn.target_column": "flood_risk",
            "fangorn.execution_id": "exec-123",
        }

    def test_parse_no_fangorn_annotations(self):
        client = KServeClient(namespace="fangorn-mlops")
        data = _mock_isvc_response()
        endpoint = client._parse_status(data)
        assert endpoint.model_metadata == {}

    def test_runtime_mapping(self):
        client = KServeClient(namespace="fangorn-mlops")
        assert client._runtime_for_framework("sklearn") == "kserve-sklearnserver"
        assert client._runtime_for_framework("pytorch") == "kserve-torchserve"
        assert (
            client._runtime_for_framework("tensorflow") == "kserve-tensorflow-serving"
        )
        assert client._runtime_for_framework("xgboost") == "kserve-xgbserver"
        assert client._runtime_for_framework("custom") == "kserve-sklearnserver"

    def test_unknown_framework_raises_instead_of_defaulting(self):
        """The old silent fallback to sklearnserver deployed an artifact onto a
        runtime that cannot load it, surfacing minutes later as an opaque
        predictor crash-loop that never mentions the framework."""
        client = KServeClient(namespace="fangorn-mlops")
        with pytest.raises(ValueError, match="Unsupported framework 'pyfunc'"):
            client._runtime_for_framework("pyfunc")

    def test_unknown_framework_error_names_the_supported_set(self):
        client = KServeClient(namespace="fangorn-mlops")
        with pytest.raises(ValueError) as exc:
            client._runtime_for_framework("lightgbm")
        message = str(exc.value)
        assert "sklearn" in message and "xgboost" in message
        # Points at the real fix for a model needing inference-time features.
        assert "model_uri=" in message


class TestCreateInferenceServiceConflictRaises:
    """Endpoint names are unique per deploy, so 409 should never happen
    in practice (would require a uuid collision). If it does, raise
    so the caller gets a clear error."""

    async def test_conflict_raises_http_error(self):
        from unittest.mock import AsyncMock, MagicMock

        import httpx
        import pytest

        client = KServeClient(namespace="fangorn-mlops")

        post_resp = MagicMock(spec=httpx.Response)
        post_resp.status_code = 409
        post_resp.text = "conflict"
        post_resp.raise_for_status = MagicMock(
            side_effect=httpx.HTTPStatusError(
                "conflict",
                request=httpx.Request("POST", "http://x"),
                response=post_resp,
            )
        )

        http = MagicMock()
        http.post = AsyncMock(return_value=post_resp)
        client._client = http

        with pytest.raises(httpx.HTTPStatusError):
            await client.create_inference_service(
                name="mlops-serve-classify-weather-a1b2c3",
                model_uri="s3://bucket/model",
                framework="sklearn",
                workspace_id="ws-A",
            )


class TestPredictorReplicas:
    @pytest.mark.parametrize("runtime_image", [None, "predictor:dev"])
    async def test_replicas_spread_and_pdb_owned_by_the_isvc(self, runtime_image):
        client = KServeClient(namespace="fangorn-mlops", min_replicas=2)
        client._client = _http_recording_posts()

        await _create(client, runtime_image)

        (isvc_call, pdb_call) = client._client.post.await_args_list
        predictor = isvc_call.kwargs["json"]["spec"]["predictor"]
        selector = {
            "serving.kserve.io/inferenceservice": "mlops-serve-x",
            "component": "predictor",
        }
        assert predictor["minReplicas"] == 2
        assert predictor["deploymentStrategy"]["rollingUpdate"] == {
            "maxUnavailable": "50%",
            "maxSurge": 1,
        }
        (spread,) = predictor["topologySpreadConstraints"]
        assert spread["topologyKey"] == "kubernetes.io/hostname"
        assert spread["whenUnsatisfiable"] == "ScheduleAnyway"
        assert spread["labelSelector"]["matchLabels"] == selector

        assert pdb_call.args[0].endswith("/fangorn-mlops/poddisruptionbudgets")
        pdb = pdb_call.kwargs["json"]
        assert pdb["spec"]["maxUnavailable"] == 1
        assert "minAvailable" not in pdb["spec"]
        assert pdb["spec"]["unhealthyPodEvictionPolicy"] == "AlwaysAllow"
        assert pdb["spec"]["selector"]["matchLabels"] == selector
        (owner,) = pdb["metadata"]["ownerReferences"]
        assert owner["kind"] == "InferenceService"
        assert owner["uid"] == "uid-1"

    @pytest.mark.parametrize("min_replicas", [2, 3])
    async def test_never_ready_with_no_replica_serving(self, min_replicas):
        """READY needs a serving pod at every size the Deployment passes through.

        Under the HPA, KServe leaves the Deployment's replicas unset, so it starts
        at 1 and the HPA scales it to minReplicas. Kubernetes marks a Deployment
        Available once ``replicas - maxUnavailable`` pods are, rounding a
        percentage down, and the ISVC's READY is that condition. With
        ``maxUnavailable: 1`` a 1-replica Deployment needs none.
        """
        client = KServeClient(namespace="fangorn-mlops", min_replicas=min_replicas)
        client._client = _http_recording_posts()

        await _create(client)

        predictor = client._client.post.await_args_list[0].kwargs["json"]["spec"][
            "predictor"
        ]
        max_unavailable = predictor["deploymentStrategy"]["rollingUpdate"][
            "maxUnavailable"
        ]
        needed = {
            replicas: replicas - _resolved_max_unavailable(max_unavailable, replicas)
            for replicas in range(1, min_replicas + 1)
        }
        assert all(count >= 1 for count in needed.values()), needed
        if min_replicas == 2:
            assert needed[2] == 1, "one replica serving should keep it ready"

    async def test_single_replica_gets_no_pdb_or_strategy(self):
        """maxUnavailable: 1 on one replica would report Ready with no pod up."""
        client = KServeClient(namespace="fangorn-mlops", min_replicas=1)
        client._client = _http_recording_posts()

        await _create(client)

        (isvc_call,) = client._client.post.await_args_list
        predictor = isvc_call.kwargs["json"]["spec"]["predictor"]
        assert predictor["minReplicas"] == 1
        assert "deploymentStrategy" not in predictor

    @pytest.mark.parametrize(
        "pdb_outcome", [403, httpx.ConnectError("refused")], ids=["4xx", "transport"]
    )
    async def test_pdb_failure_does_not_fail_the_deploy(self, pdb_outcome):
        client = KServeClient(namespace="fangorn-mlops", min_replicas=2)
        client._client = _http_recording_posts(pdb_outcome)

        isvc = await _create(client)

        assert isvc["metadata"]["name"] == "mlops-serve-x"
        assert client._client.post.await_count == 2


_PREDICTOR_IMAGES = [None, "fangorn-predictor:dev"]


async def _created_manifest(client: KServeClient, runtime_image: str | None) -> dict:
    """The InferenceService the client POSTs, and its predictor container."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = 201
    http = MagicMock()
    http.post = AsyncMock(return_value=response)
    client._client = http
    await client.create_inference_service(
        name="mlops-serve-classify-weather-a1b2c3",
        model_uri="s3://bucket/model",
        runtime_image=runtime_image,
        workspace_id="ws-A",
    )
    return http.post.await_args.kwargs["json"]


def _predictor_container(manifest: dict) -> dict:
    predictor = manifest["spec"]["predictor"]
    return (
        predictor["containers"][0] if "containers" in predictor else predictor["model"]
    )


class TestCreateInferenceServiceRelease:
    """The release the client was given reaches every endpoint it creates, on a
    built-in runtime and on the predictor image alike."""

    @pytest.mark.parametrize("runtime_image", _PREDICTOR_IMAGES)
    async def test_it_is_annotated_and_in_the_predictor_env(
        self, runtime_image: str | None
    ) -> None:
        client = KServeClient(namespace="fangorn-mlops", release="4260aa8bd")
        manifest = await _created_manifest(client, runtime_image)
        assert manifest["metadata"]["annotations"]["fangorn.dev/release"] == (
            "4260aa8bd"
        )
        assert {"name": "FANGORN_RELEASE", "value": "4260aa8bd"} in (
            _predictor_container(manifest)["env"]
        )

    @pytest.mark.parametrize("runtime_image", _PREDICTOR_IMAGES)
    async def test_unset_it_stamps_nothing(self, runtime_image: str | None) -> None:
        manifest = await _created_manifest(
            KServeClient(namespace="fangorn-mlops"), runtime_image
        )
        env = _predictor_container(manifest).get("env", [])
        assert "fangorn.dev/release" not in manifest["metadata"]["annotations"]
        assert "FANGORN_RELEASE" not in {entry["name"] for entry in env}

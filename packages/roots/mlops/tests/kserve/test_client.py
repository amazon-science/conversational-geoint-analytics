"""Tests for KServe inference client."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from fangorn.roots.mlops.kserve.clients.kserve import KServeInferenceClient
from fangorn.roots.mlops.kserve.models.inference import (
    ContainerDiagnostic,
    InferenceEndpoint,
    PodDiagnostic,
)


@pytest.fixture
def client():
    return KServeInferenceClient(namespace="test-ns", request_timeout=30.0)


@pytest.fixture
def ready_endpoint():
    return InferenceEndpoint(
        name="mlops-serve-flood",
        model_name="flood_model",
        model_version="3",
        url="http://mlops-serve-flood.test-ns.svc.cluster.local",
        status="READY",
        framework="sklearn",
        workspace_id="ws-abc",
    )


@pytest.fixture
def sample_isvc_json():
    return {
        "metadata": {
            "name": "mlops-serve-flood",
            "namespace": "test-ns",
            "labels": {
                "app.kubernetes.io/managed-by": "fangorn-mlops",
                "fangorn.mlops/model-name": "flood_model",
                "fangorn.mlops/model-version": "3",
                "fangorn.mlops/workspace-id": "ws-abc",
            },
            "creationTimestamp": "2026-03-15T10:00:00Z",
        },
        "spec": {
            "predictor": {
                "model": {
                    "modelFormat": {"name": "sklearn"},
                    "storageUri": "s3://bucket/models/flood/3",
                },
            },
        },
        "status": {
            "url": "http://mlops-serve-flood.test-ns.svc.cluster.local",
            "conditions": [
                {"type": "Ready", "status": "True"},
            ],
        },
    }


class TestParseEndpoint:
    def test_parse_ready_endpoint(self, client, sample_isvc_json):
        endpoint = client._parse_endpoint(sample_isvc_json)

        assert endpoint.name == "mlops-serve-flood"
        assert endpoint.model_name == "flood_model"
        assert endpoint.model_version == "3"
        assert endpoint.status == "READY"
        assert endpoint.framework == "sklearn"
        assert endpoint.workspace_id == "ws-abc"
        assert endpoint.is_ready is True
        assert endpoint.url == "http://mlops-serve-flood.test-ns.svc.cluster.local"

    def test_parse_pending_endpoint(self, client, sample_isvc_json):
        sample_isvc_json["status"]["conditions"] = [
            {"type": "Ready", "status": "Unknown"}
        ]
        sample_isvc_json["status"]["url"] = None

        endpoint = client._parse_endpoint(sample_isvc_json)
        assert endpoint.status == "PENDING"
        assert endpoint.is_ready is False

    def test_parse_failed_endpoint(self, client, sample_isvc_json):
        sample_isvc_json["status"]["conditions"] = [
            {"type": "Ready", "status": "False"}
        ]

        endpoint = client._parse_endpoint(sample_isvc_json)
        assert endpoint.status == "FAILED"
        assert endpoint.is_ready is False

    def test_parse_captures_ready_condition_reason_and_message(
        self, client, sample_isvc_json
    ):
        """The not-ready cause travels on the endpoint so callers don't guess."""
        sample_isvc_json["status"]["conditions"] = [
            {
                "type": "Ready",
                "status": "False",
                "reason": "PredictorConfigurationReady",
                "message": "Revision failed: model artifact failed to load",
            }
        ]

        endpoint = client._parse_endpoint(sample_isvc_json)
        assert endpoint.status_reason == "PredictorConfigurationReady"
        assert "failed to load" in endpoint.status_message

    def test_parse_no_conditions(self, client, sample_isvc_json):
        sample_isvc_json["status"]["conditions"] = []

        endpoint = client._parse_endpoint(sample_isvc_json)
        assert endpoint.status == "UNKNOWN"
        assert endpoint.conditions == []

    def test_parse_keeps_the_failure_reason_and_message(self, client, sample_isvc_json):
        """``FAILED`` alone is undiagnosable; the cause is in reason/message.

        This is the shape a model-backed deploy actually failed in: the aggregate
        ``Ready`` condition says nothing useful, while the predictor sub-condition
        names the storage-initializer failure. Dropping either would leave a CI
        log that reports the verdict and not the cause — and the ISVC is torn down
        before anyone reads it, so it cannot be recovered afterwards.
        """
        sample_isvc_json["status"]["conditions"] = [
            {"type": "PredictorConfigurationReady", "status": "True"},
            {
                "type": "PredictorReady",
                "status": "False",
                "reason": "ModelLoadFailed",
                "message": "storage-initializer: failed to fetch models:/vessel/1",
            },
            {"type": "Ready", "status": "False", "reason": "PredictorNotReady"},
        ]

        endpoint = client._parse_endpoint(sample_isvc_json)

        assert endpoint.status == "FAILED"
        assert len(endpoint.conditions) == 3
        predictor = next(c for c in endpoint.conditions if c.type == "PredictorReady")
        assert predictor.reason == "ModelLoadFailed"
        assert "failed to fetch models:/vessel/1" in predictor.message
        # Ready first, then the sub-condition that explains it; the satisfied
        # condition is excluded.
        assert [c.type for c in endpoint.unsatisfied_conditions] == [
            "Ready",
            "PredictorReady",
        ]

    def test_parse_tolerates_conditions_without_reason_or_message(
        self, client, sample_isvc_json
    ):
        """Kubernetes omits both keys on a satisfied condition."""
        sample_isvc_json["status"]["conditions"] = [
            {"type": "Ready", "status": "True", "reason": None, "message": None},
        ]

        endpoint = client._parse_endpoint(sample_isvc_json)

        assert endpoint.conditions[0].reason == ""
        assert endpoint.conditions[0].message == ""
        assert endpoint.unsatisfied_conditions == []

    def test_parse_skips_a_condition_with_no_type(self, client, sample_isvc_json):
        """A typeless condition cannot be interpreted, so it is not carried."""
        sample_isvc_json["status"]["conditions"] = [
            {"status": "False", "message": "orphaned"},
            {"type": "Ready", "status": "True"},
        ]

        endpoint = client._parse_endpoint(sample_isvc_json)
        assert [c.type for c in endpoint.conditions] == ["Ready"]

    def test_parse_missing_labels(self, client):
        minimal = {
            "metadata": {"name": "bare-endpoint"},
            "spec": {"predictor": {"model": {}}},
            "status": {},
        }
        endpoint = client._parse_endpoint(minimal)
        assert endpoint.name == "bare-endpoint"
        assert endpoint.model_name == "bare-endpoint"  # falls back to metadata name
        assert endpoint.framework == "sklearn"
        assert endpoint.model_metadata == {}

    def test_parse_model_metadata_from_annotations(self, client, sample_isvc_json):
        sample_isvc_json["metadata"]["annotations"] = {
            "serving.kserve.io/deploymentMode": "RawDeployment",
            "fangorn.feature_columns": '["temp", "humidity"]',
            "fangorn.target_column": "flood_risk",
        }
        endpoint = client._parse_endpoint(sample_isvc_json)

        assert endpoint.model_metadata == {
            "fangorn.feature_columns": '["temp", "humidity"]',
            "fangorn.target_column": "flood_risk",
        }
        assert endpoint.feature_columns == ["temp", "humidity"]
        assert endpoint.target_column == "flood_risk"

    def test_parse_no_fangorn_annotations(self, client, sample_isvc_json):
        sample_isvc_json["metadata"]["annotations"] = {
            "serving.kserve.io/deploymentMode": "RawDeployment",
        }
        endpoint = client._parse_endpoint(sample_isvc_json)
        assert endpoint.model_metadata == {}


class TestParsePod:
    """Container states are where ``MinimumReplicasUnavailable`` becomes specific."""

    def test_init_containers_come_first_and_are_labelled(self, client):
        """Ordering is the diagnosis: storage-initializer failing means the
        predictor never ran, so it must be read before the predictor's state."""
        pod = client._parse_pod({
            "metadata": {"name": "mlops-serve-vessel-predictor-abc"},
            "status": {
                "phase": "Pending",
                "initContainerStatuses": [
                    {
                        "name": "storage-initializer",
                        "ready": False,
                        "restartCount": 0,
                        "state": {
                            "terminated": {
                                "exitCode": 1,
                                "reason": "Error",
                                "message": "403 Forbidden",
                            }
                        },
                    }
                ],
                "containerStatuses": [
                    {
                        "name": "kserve-container",
                        "ready": False,
                        "restartCount": 0,
                        "state": {"waiting": {"reason": "PodInitializing"}},
                    }
                ],
            },
        })

        assert pod.name == "mlops-serve-vessel-predictor-abc"
        assert pod.phase == "Pending"
        assert [c.name for c in pod.containers] == [
            "storage-initializer",
            "kserve-container",
        ]
        assert pod.containers[0].is_init is True
        assert pod.containers[0].state == "terminated"
        assert pod.containers[0].exit_code == 1
        assert pod.containers[1].is_init is False

    def test_crash_loop_takes_the_exit_code_from_last_state(self, client):
        """The live state is only ``CrashLoopBackOff``; the exit code that says
        *how* it died is on the previous instance."""
        pod = client._parse_pod({
            "metadata": {"name": "p"},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "name": "kserve-container",
                        "ready": False,
                        "restartCount": 4,
                        "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                        "lastState": {"terminated": {"exitCode": 139}},
                    }
                ],
            },
        })

        container = pod.containers[0]
        assert container.state == "waiting"
        assert container.reason == "CrashLoopBackOff"
        assert container.exit_code == 139
        assert container.restart_count == 4
        assert "SIGSEGV" in container.summary()

    def test_a_healthy_container_has_no_unready_entry(self, client):
        pod = client._parse_pod({
            "metadata": {"name": "p"},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "name": "kserve-container",
                        "ready": True,
                        "restartCount": 0,
                        "state": {"running": {"startedAt": "2026-03-15T10:00:00Z"}},
                        "image": "fangorn-predictor:dev",
                        "imageID": "docker.io/library/fangorn-predictor@sha256:9a",
                    }
                ],
            },
        })

        assert pod.containers[0].state == "running"
        assert pod.unready_containers == []
        # The digest the node pulled, which the tag does not pin.
        assert pod.containers[0].image == "fangorn-predictor:dev"
        assert pod.containers[0].image_id == (
            "docker.io/library/fangorn-predictor@sha256:9a"
        )

    def test_parse_pod_tolerates_a_bare_status(self, client):
        """A just-created pod has no container statuses at all."""
        pod = client._parse_pod({"metadata": {"name": "p"}, "status": {}})

        assert pod.phase == "Unknown"
        assert pod.containers == []


class TestContainerToLog:
    """Reading logs from a container that never started buys a guaranteed 400."""

    def test_picks_a_terminated_container(self, client):
        pod = PodDiagnostic(
            name="p",
            containers=[
                ContainerDiagnostic(
                    name="storage-initializer", is_init=True, state="terminated"
                )
            ],
        )
        chosen = client._container_to_log(pod)
        assert chosen is not None and chosen.name == "storage-initializer"

    def test_picks_a_restarted_container(self, client):
        pod = PodDiagnostic(
            name="p",
            containers=[
                ContainerDiagnostic(
                    name="kserve-container", state="waiting", restart_count=3
                )
            ],
        )
        chosen = client._container_to_log(pod)
        assert chosen is not None and chosen.name == "kserve-container"

    def test_skips_a_container_that_never_ran(self, client):
        """``ImagePullBackOff`` is already the whole answer and has no output."""
        pod = PodDiagnostic(
            name="p",
            containers=[
                ContainerDiagnostic(
                    name="kserve-container",
                    state="waiting",
                    reason="ImagePullBackOff",
                )
            ],
        )
        assert client._container_to_log(pod) is None

    def test_skips_a_ready_container(self, client):
        pod = PodDiagnostic(
            name="p",
            containers=[
                ContainerDiagnostic(
                    name="kserve-container",
                    ready=True,
                    state="running",
                    restart_count=2,
                )
            ],
        )
        assert client._container_to_log(pod) is None


class TestCollectPodDiagnostics:
    @pytest.fixture
    def crash_looping_pod_list(self):
        return {
            "items": [
                {
                    "metadata": {"name": "mlops-serve-vessel-predictor-abc"},
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [
                            {
                                "name": "kserve-container",
                                "ready": False,
                                "restartCount": 2,
                                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                                "lastState": {"terminated": {"exitCode": 1}},
                            }
                        ],
                    },
                }
            ]
        }

    @pytest.mark.asyncio
    async def test_selects_predictor_pods_by_the_kserve_label(
        self, client, crash_looping_pod_list
    ):
        """KServe's own label — Fangorn sets no custom labels on predictor pods,
        so a Fangorn-specific selector would silently match nothing."""
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = crash_looping_pod_list
        log_resp = MagicMock(status_code=200, text="Traceback...\nValueError: boom")

        mock_http = AsyncMock()
        mock_http.get = AsyncMock(side_effect=[list_resp, log_resp])
        client._k8s_client = mock_http

        pods = await client.collect_pod_diagnostics("mlops-serve-vessel")

        list_call = mock_http.get.await_args_list[0]
        assert "/api/v1/namespaces/test-ns/pods" in list_call[0][0]
        assert list_call[1]["params"]["labelSelector"] == (
            "serving.kserve.io/inferenceservice=mlops-serve-vessel"
        )
        assert len(pods) == 1
        assert "ValueError: boom" in pods[0].logs

    @pytest.mark.asyncio
    async def test_reads_the_previous_instance_for_a_restarted_container(
        self, client, crash_looping_pod_list
    ):
        """The live instance is the fresh start *after* the crash; its log shows a
        hopeful boot sequence while the traceback sits in the one before it."""
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = crash_looping_pod_list
        log_resp = MagicMock(status_code=200, text="crash")

        mock_http = AsyncMock()
        mock_http.get = AsyncMock(side_effect=[list_resp, log_resp])
        client._k8s_client = mock_http

        await client.collect_pod_diagnostics("mlops-serve-vessel")

        log_call = mock_http.get.await_args_list[1]
        assert "/pods/mlops-serve-vessel-predictor-abc/log" in log_call[0][0]
        assert log_call[1]["params"]["previous"] == "true"
        assert log_call[1]["params"]["container"] == "kserve-container"

    @pytest.mark.asyncio
    async def test_no_log_read_when_no_container_has_run(self, client):
        """One API call, not two: an ImagePullBackOff container has no output."""
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = {
            "items": [
                {
                    "metadata": {"name": "p"},
                    "status": {
                        "phase": "Pending",
                        "containerStatuses": [
                            {
                                "name": "kserve-container",
                                "ready": False,
                                "restartCount": 0,
                                "state": {"waiting": {"reason": "ImagePullBackOff"}},
                            }
                        ],
                    },
                }
            ]
        }

        mock_http = AsyncMock()
        mock_http.get = AsyncMock(return_value=list_resp)
        client._k8s_client = mock_http

        pods = await client.collect_pod_diagnostics("mlops-serve-vessel")

        assert mock_http.get.await_count == 1
        assert pods[0].logs == ""

    @pytest.mark.asyncio
    async def test_a_failed_log_read_does_not_lose_the_pod_state(
        self, client, crash_looping_pod_list
    ):
        """Logs are best-effort; the container state is already the useful part."""
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = crash_looping_pod_list

        mock_http = AsyncMock()
        mock_http.get = AsyncMock(
            side_effect=[list_resp, httpx.ConnectError("connection reset")]
        )
        client._k8s_client = mock_http

        pods = await client.collect_pod_diagnostics("mlops-serve-vessel")

        assert len(pods) == 1
        assert pods[0].containers[0].reason == "CrashLoopBackOff"
        assert "ConnectError" in pods[0].logs

    @pytest.mark.asyncio
    async def test_no_pods_returns_empty(self, client):
        """An ISVC whose Deployment made no pods — itself the diagnosis."""
        list_resp = MagicMock(status_code=200)
        list_resp.json.return_value = {"items": []}

        mock_http = AsyncMock()
        mock_http.get = AsyncMock(return_value=list_resp)
        client._k8s_client = mock_http

        assert await client.collect_pod_diagnostics("mlops-serve-vessel") == []


class TestPredict:
    @pytest.mark.asyncio
    async def test_predict_not_ready(self, client):
        endpoint = InferenceEndpoint(name="down", model_name="m", status="PENDING")
        with pytest.raises(ValueError, match="not ready"):
            await client.predict(endpoint, [[1.0, 2.0]])

    @pytest.mark.asyncio
    async def test_predict_success(self, client, ready_endpoint):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"predictions": [0, 1, 0]}

        mock_http = AsyncMock()
        mock_http.post = AsyncMock(return_value=mock_response)
        client._inference_client = mock_http

        result = await client.predict(ready_endpoint, [[1.0], [2.0], [3.0]])
        assert result == [0, 1, 0]

        mock_http.post.assert_called_once()
        call_args = mock_http.post.call_args
        assert ":predict" in call_args[0][0]

    @pytest.mark.asyncio
    async def test_predict_http_error(self, client, ready_endpoint):
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500", request=MagicMock(), response=mock_response
        )

        mock_http = AsyncMock()
        mock_http.post = AsyncMock(return_value=mock_response)
        client._inference_client = mock_http

        with pytest.raises(httpx.HTTPStatusError):
            await client.predict(ready_endpoint, [[1.0]])

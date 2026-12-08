"""KServe InferenceService client.

Manages model serving endpoints via the KServe CRD API in
RawDeployment mode (no Knative/Istio dependency).
"""

from datetime import datetime, timezone

import httpx

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.clients._k8s_auth import (
    _SA_TOKEN_PATH,
    create_k8s_client,
)
from fangorn.roots.mlops.training.clients._k8s_isvc import list_managed_isvcs
from fangorn.roots.mlops.training.models.serving import ModelEndpoint
from fangorn.roots.mlops.training.release import RELEASE_ANNOTATION

# The rollout's maxUnavailable for a multi-replica predictor, as a percentage
# rather than 1. Under the HPA, KServe leaves the Deployment's replicas unset,
# so it starts at 1 replica until the HPA scales it to minReplicas. With
# maxUnavailable 1, that one replica counts as Available with no pod running,
# and the ISVC reports READY. Kubernetes rounds the percentage down: 0 of 1
# replica, so the first pod must be ready, then 1 of 2, so one replica serving
# keeps the endpoint ready.
_MAX_UNAVAILABLE = "50%"


class KServeClient:
    """Client for KServe InferenceService CRDs via K8s API."""

    KSERVE_API = "/apis/serving.kserve.io/v1beta1"

    def __init__(
        self,
        namespace: str = "fangorn-platform",
        default_runtime: str = "kserve-sklearnserver",
        timeout: float = 30.0,
        image_pull_policy: str = "IfNotPresent",
        min_replicas: int = 1,
        release: str = "",
    ) -> None:
        self._namespace = namespace
        self._default_runtime = default_runtime
        self._timeout = timeout
        self._image_pull_policy = image_pull_policy
        self._min_replicas = min_replicas
        self._release = release
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client with in-cluster auth."""
        if self._client is not None:
            return self._client

        if _SA_TOKEN_PATH.exists():
            self._client = create_k8s_client(timeout=self._timeout)
        else:
            self._client = httpx.AsyncClient(
                base_url="http://localhost:8001",
                headers={"Content-Type": "application/json"},
                timeout=self._timeout,
            )
            logger.info("KServe client: local dev mode (kubectl proxy)")

        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def create_inference_service(
        self,
        name: str,
        model_uri: str,
        framework: str = "sklearn",
        runtime_image: str | None = None,
        resources: dict | None = None,
        workspace_id: str = "",
        annotations: dict[str, str] | None = None,
        command: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        service_account_name: str = "fangorn-platform",
        env_from: list[dict] | None = None,
    ) -> dict:
        """Create a KServe InferenceService.

        Two predictor modes, selected by ``runtime_image``:
        - **Built-in runtime** (default): uses KServe's model server for
          the given framework (sklearn, pytorch, xgboost, tensorflow).
        - **Custom container**: uses the provided image directly, passing
          the model URI via STORAGE_URI env var.

        With a release set, both modes get it as the ``fangorn.dev/release``
        annotation and the predictor's FANGORN_RELEASE.
        """
        client = await self._get_client()

        labels = {
            "app.kubernetes.io/managed-by": "fangorn-mlops",
            "fangorn.mlops/workspace-id": workspace_id,
        }

        res = resources or {
            "requests": {"memory": "512Mi", "cpu": "250m"},
            "limits": {"memory": "1Gi", "cpu": "1"},
        }

        isvc_annotations = {
            "serving.kserve.io/deploymentMode": "RawDeployment",
        }
        if annotations:
            isvc_annotations.update(annotations)
        release_env: list[dict[str, str]] = []
        if self._release:
            isvc_annotations[RELEASE_ANNOTATION] = self._release
            release_env = [{"name": "FANGORN_RELEASE", "value": self._release}]

        if runtime_image:
            env_list = [{"name": "STORAGE_URI", "value": model_uri}, *release_env]
            if extra_env:
                env_list.extend({"name": k, "value": v} for k, v in extra_env.items())
            container: dict = {
                "name": "kserve-container",
                "image": runtime_image,
                "imagePullPolicy": self._image_pull_policy,
                "resources": res,
                "env": env_list,
            }
            if command:
                container["command"] = command
            if env_from:
                container["envFrom"] = env_from
            predictor_spec = {
                "serviceAccountName": service_account_name,
                "containers": [container],
            }
        else:
            runtime = self._runtime_for_framework(framework)
            predictor_spec = {
                "serviceAccountName": service_account_name,
                "model": {
                    "modelFormat": {"name": framework},
                    "storageUri": model_uri,
                    "runtime": runtime,
                    "resources": res,
                },
            }
            if release_env:
                predictor_spec["model"]["env"] = release_env
            if env_from:
                predictor_spec["model"]["envFrom"] = env_from

        pod_selector = {
            "serving.kserve.io/inferenceservice": name,
            "component": "predictor",
        }
        predictor_spec["minReplicas"] = self._min_replicas
        if self._min_replicas > 1:
            # Ready once one replica serves, not only when every replica does,
            # and never with none (see _MAX_UNAVAILABLE).
            predictor_spec["deploymentStrategy"] = {
                "type": "RollingUpdate",
                "rollingUpdate": {
                    "maxUnavailable": _MAX_UNAVAILABLE,
                    "maxSurge": 1,
                },
            }
        predictor_spec["topologySpreadConstraints"] = [
            {
                "maxSkew": 1,
                "topologyKey": "kubernetes.io/hostname",
                "whenUnsatisfiable": "ScheduleAnyway",
                "labelSelector": {"matchLabels": pod_selector},
            }
        ]

        manifest = {
            "apiVersion": "serving.kserve.io/v1beta1",
            "kind": "InferenceService",
            "metadata": {
                "name": name,
                "namespace": self._namespace,
                "labels": labels,
                "annotations": isvc_annotations,
            },
            "spec": {"predictor": predictor_spec},
        }

        url = f"{self.KSERVE_API}/namespaces/{self._namespace}/inferenceservices"
        resp = await client.post(url, json=manifest)
        if resp.status_code >= 400:
            logger.error(
                f"InferenceService creation failed ({resp.status_code}): "
                f"{resp.text[:500]}"
            )
        resp.raise_for_status()
        isvc = resp.json()
        if self._min_replicas > 1:
            await self._create_disruption_budget(isvc, pod_selector)
        return isvc

    async def _create_disruption_budget(
        self, isvc: dict, pod_selector: dict[str, str]
    ) -> None:
        """Drain at most one replica at a time; deleted with the ISVC."""
        client = await self._get_client()
        metadata = isvc["metadata"]
        pdb = {
            "apiVersion": "policy/v1",
            "kind": "PodDisruptionBudget",
            "metadata": {
                "name": metadata["name"],
                "namespace": self._namespace,
                "labels": {"app.kubernetes.io/managed-by": "fangorn-mlops"},
                "ownerReferences": [
                    {
                        "apiVersion": "serving.kserve.io/v1beta1",
                        "kind": "InferenceService",
                        "name": metadata["name"],
                        "uid": metadata["uid"],
                    }
                ],
            },
            "spec": {
                "maxUnavailable": 1,
                "unhealthyPodEvictionPolicy": "AlwaysAllow",
                "selector": {"matchLabels": pod_selector},
            },
        }
        url = f"/apis/policy/v1/namespaces/{self._namespace}/poddisruptionbudgets"
        try:
            resp = await client.post(url, json=pdb)
            resp.raise_for_status()
        except httpx.HTTPError as e:
            logger.warning(
                "PodDisruptionBudget creation failed; endpoint serves unprotected",
                name=metadata["name"],
                error=str(e),
            )

    async def get_inference_service(self, name: str) -> ModelEndpoint:
        """Get structured status of an InferenceService."""
        data = await self._get_raw(name)
        return self._parse_status(data)

    async def list_inference_services(
        self, workspace_id: str | None = None
    ) -> list[ModelEndpoint]:
        """List every InferenceService, optionally filtered by workspace.

        Follows the API server's ``continue`` token, so no endpoint is dropped
        past the first page.
        """
        client = await self._get_client()
        items = await list_managed_isvcs(
            client, self._namespace, workspace_id=workspace_id
        )
        return [self._parse_status(item) for item in items]

    async def _get_raw(self, name: str) -> dict:
        """Get raw InferenceService JSON."""
        client = await self._get_client()
        url = f"{self.KSERVE_API}/namespaces/{self._namespace}/inferenceservices/{name}"
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()

    def _runtime_for_framework(self, framework: str) -> str:
        """Map framework name to KServe runtime.

        Raises on an unknown framework rather than silently falling back to
        the sklearn default. The fallback made a typo — or a framework we
        genuinely don't serve, like ``pyfunc`` — deploy onto a runtime that
        cannot load the artifact, surfacing minutes later as an opaque
        predictor crash-loop with no mention of the framework.
        """
        runtimes = {
            "sklearn": "kserve-sklearnserver",
            "pytorch": "kserve-torchserve",
            "tensorflow": "kserve-tensorflow-serving",
            "xgboost": "kserve-xgbserver",
            "custom": self._default_runtime,
        }
        runtime = runtimes.get(framework)
        if runtime is None:
            raise ValueError(
                f"Unsupported framework {framework!r}. Supported: "
                f"{', '.join(sorted(runtimes))}. To serve a model that needs "
                "feature engineering at inference, deploy model-backed compute "
                "— ml.deploy(code=..., model_uri=...) — instead of naming a "
                "new framework."
            )
        return runtime

    def _parse_status(self, data: dict) -> ModelEndpoint:
        """Parse InferenceService CRD into ModelEndpoint model."""
        metadata = data.get("metadata", {})
        spec = data.get("spec", {})
        status = data.get("status", {})
        labels = metadata.get("labels", {})

        predictor = spec.get("predictor", {})
        model = predictor.get("model", {})
        if model:
            framework = model.get("modelFormat", {}).get("name", "sklearn")
        elif predictor.get("containers"):
            framework = "custom"
        else:
            framework = "sklearn"

        conditions = status.get("conditions", [])
        endpoint_status = "UNKNOWN"
        for c in conditions:
            if c.get("type") == "Ready":
                if c.get("status") == "True":
                    endpoint_status = "READY"
                elif c.get("status") == "False":
                    endpoint_status = "FAILED"
                else:
                    endpoint_status = "PENDING"
                break

        url = status.get("url") or status.get("address", {}).get("url")

        created_at = datetime.now(tz=timezone.utc)
        if metadata.get("creationTimestamp"):
            created_at = datetime.fromisoformat(
                metadata["creationTimestamp"].replace("Z", "+00:00")
            )

        # Read model metadata from ISVC annotations (fangorn.* keys)
        annotations = metadata.get("annotations", {})
        model_metadata = {
            k: v for k, v in annotations.items() if k.startswith("fangorn.")
        }

        return ModelEndpoint(
            name=metadata.get("name", "unknown"),
            model_name=labels.get("fangorn.mlops/model-name", metadata.get("name", "")),
            model_version=labels.get("fangorn.mlops/model-version", ""),
            url=url,
            status=endpoint_status,
            workspace_id=labels.get("fangorn.mlops/workspace-id", ""),
            created_at=created_at,
            framework=framework,
            model_metadata=model_metadata,
        )

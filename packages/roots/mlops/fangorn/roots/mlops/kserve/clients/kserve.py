"""KServe inference client.

Discovers deployed InferenceServices and sends prediction requests.
Uses the K8s API for discovery and direct HTTP for inference.
"""

from datetime import datetime

import httpx

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.kserve.models.inference import (
    ContainerDiagnostic,
    EndpointCondition,
    InferenceEndpoint,
    PodDiagnostic,
)
from fangorn.roots.mlops.training.clients._k8s_auth import (
    _SA_CA_PATH,
    _SA_TOKEN_PATH,
    ServiceAccountAuth,
)
from fangorn.roots.mlops.training.clients._k8s_isvc import list_managed_isvcs

# How much of a failed container's output to keep. Enough for a Python traceback
# plus the lines before it; short enough that the tool response stays readable.
_LOG_TAIL_LINES = 50


class KServeInferenceClient:
    """Client for discovering and invoking KServe InferenceServices."""

    KSERVE_API = "/apis/serving.kserve.io/v1beta1"
    CORE_API = "/api/v1"

    def __init__(
        self,
        namespace: str = "fangorn-mlops",
        request_timeout: float = 120.0,
    ) -> None:
        self._namespace = namespace
        self._request_timeout = request_timeout
        self._k8s_client: httpx.AsyncClient | None = None
        self._inference_client: httpx.AsyncClient | None = None

    async def _get_k8s_client(self) -> httpx.AsyncClient:
        """Get or create the K8s API client with in-cluster auth."""
        if self._k8s_client is not None:
            return self._k8s_client

        if not _SA_TOKEN_PATH.exists():
            raise RuntimeError(
                "KServe client cannot initialize: "
                "no in-cluster credentials found at "
                f"{_SA_TOKEN_PATH}"
            )

        self._k8s_client = httpx.AsyncClient(
            base_url="https://kubernetes.default.svc",
            auth=ServiceAccountAuth(),
            headers={"Content-Type": "application/json"},
            verify=str(_SA_CA_PATH),
            timeout=TIMEOUTS.internal_standard,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )

        return self._k8s_client

    async def _get_inference_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client for inference requests."""
        if self._inference_client is not None:
            return self._inference_client

        self._inference_client = httpx.AsyncClient(
            timeout=self._request_timeout,
            headers={"Content-Type": "application/json"},
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )
        return self._inference_client

    async def close(self) -> None:
        """Close HTTP clients."""
        if self._k8s_client:
            await self._k8s_client.aclose()
            self._k8s_client = None
        if self._inference_client:
            await self._inference_client.aclose()
            self._inference_client = None

    async def list_endpoints(
        self, workspace_id: str | None = None
    ) -> list[InferenceEndpoint]:
        """List every deployed InferenceService, optionally filtered by workspace.

        Follows the API server's ``continue`` token, so no endpoint is dropped
        past the first page.
        """
        client = await self._get_k8s_client()
        items = await list_managed_isvcs(
            client, self._namespace, workspace_id=workspace_id
        )
        return [self._parse_endpoint(item) for item in items]

    async def get_endpoint(self, name: str) -> InferenceEndpoint:
        """Get a specific InferenceService by name."""
        client = await self._get_k8s_client()
        url = f"{self.KSERVE_API}/namespaces/{self._namespace}/inferenceservices/{name}"
        resp = await client.get(url)
        resp.raise_for_status()
        return self._parse_endpoint(resp.json())

    async def collect_pod_diagnostics(self, name: str) -> list[PodDiagnostic]:
        """Read the predictor pods behind an InferenceService and why they aren't up.

        The ISVC's own conditions stop at "Deployment does not have minimum
        availability", which is equally true of a pod pulling a 500MB image, a pod
        whose storage-initializer could not fetch ``models:/…``, and a pod
        crash-looping on unpickle. The distinction only exists at pod level:
        container states, exit codes, and the log tail.

        Only unready containers get a log read, and only when there is reason to
        expect output — a container still waiting on ``ImagePullBackOff`` has never
        run and has no logs, so asking costs a round-trip for a guaranteed 400.

        Args:
            name: InferenceService name.

        Returns:
            One entry per predictor pod. Empty if the Deployment has not created
            any pods yet, which is itself diagnostic.
        """
        client = await self._get_k8s_client()
        resp = await client.get(
            f"{self.CORE_API}/namespaces/{self._namespace}/pods",
            params={"labelSelector": f"serving.kserve.io/inferenceservice={name}"},
        )
        resp.raise_for_status()

        diagnostics = []
        for pod in resp.json().get("items", []):
            diagnostic = self._parse_pod(pod)
            failing = self._container_to_log(diagnostic)
            if failing is not None:
                diagnostic.logs = await self._read_container_logs(
                    diagnostic.name, failing
                )
            diagnostics.append(diagnostic)
        return diagnostics

    def _parse_pod(self, pod: dict) -> PodDiagnostic:
        """Parse a pod object into a :class:`PodDiagnostic`."""
        status = pod.get("status", {})
        containers = [
            self._parse_container_status(cs, is_init=True)
            for cs in status.get("initContainerStatuses", []) or []
        ]
        containers += [
            self._parse_container_status(cs, is_init=False)
            for cs in status.get("containerStatuses", []) or []
        ]
        return PodDiagnostic(
            name=pod.get("metadata", {}).get("name", "unknown"),
            phase=status.get("phase", "Unknown"),
            containers=containers,
        )

    @staticmethod
    def _parse_container_status(status: dict, *, is_init: bool) -> ContainerDiagnostic:
        """Flatten a containerStatus's one-of ``state`` into flat fields.

        Kubernetes reports the *current* state under ``state`` and the previous
        one under ``lastState``. For a crash-looping container the current state is
        the uninformative ``waiting: CrashLoopBackOff``; the exit code that says
        *how* it died is in ``lastState.terminated``, so that is preferred when
        present.
        """
        state_name, reason, message, exit_code = "unknown", "", "", None

        terminated = (status.get("lastState") or {}).get("terminated") or {}
        current = status.get("state") or {}
        if "terminated" in current:
            terminated = current["terminated"] or terminated
            state_name = "terminated"
        elif "waiting" in current:
            state_name = "waiting"
        elif "running" in current:
            state_name = "running"

        if state_name == "waiting":
            waiting = current.get("waiting") or {}
            reason = str(waiting.get("reason", "") or "")
            message = str(waiting.get("message", "") or "")

        if terminated:
            # Carried even for a waiting container: CrashLoopBackOff plus the
            # previous instance's exit code is the whole diagnosis.
            exit_code = terminated.get("exitCode")
            reason = reason or str(terminated.get("reason", "") or "")
            message = message or str(terminated.get("message", "") or "")

        return ContainerDiagnostic(
            name=str(status.get("name", "unknown")),
            is_init=is_init,
            ready=bool(status.get("ready", False)),
            restart_count=int(status.get("restartCount", 0) or 0),
            state=state_name,
            reason=reason,
            message=message,
            exit_code=exit_code,
            image=str(status.get("image", "") or ""),
            image_id=str(status.get("imageID", "") or ""),
        )

    @staticmethod
    def _container_to_log(pod: PodDiagnostic) -> ContainerDiagnostic | None:
        """Pick the one container worth reading logs from, if any.

        The first unready container that has actually run: it either terminated or
        has restarted, both of which mean output exists. A container that never
        started (``ImagePullBackOff``, ``CreateContainerConfigError``) is skipped
        because its reason is already the answer and its log read would 400.
        """
        for container in pod.unready_containers:
            if container.state == "terminated" or container.restart_count > 0:
                return container
        return None

    async def _read_container_logs(
        self, pod_name: str, container: ContainerDiagnostic
    ) -> str:
        """Fetch a bounded log tail, preferring the instance that crashed.

        ``previous=true`` for a restarted container: the live instance is the
        fresh start after the crash, so its log shows a hopeful boot sequence
        while the traceback that matters is in the one before it.

        A failure here is swallowed to a short note. Logs are best-effort — the
        pod state above is already useful, and losing it because a log read 404'd
        on an evicted pod would be a bad trade.
        """
        client = await self._get_k8s_client()
        params: dict[str, str | int] = {
            "container": container.name,
            "tailLines": _LOG_TAIL_LINES,
        }
        if container.restart_count > 0 and container.state != "terminated":
            params["previous"] = "true"
        try:
            resp = await client.get(
                f"{self.CORE_API}/namespaces/{self._namespace}/pods/{pod_name}/log",
                params=params,
            )
            if resp.status_code >= 400:
                return f"<no logs available: HTTP {resp.status_code}>"
            return resp.text
        except httpx.HTTPError as e:
            logger.warning(f"Could not read logs for {pod_name}/{container.name}: {e}")
            return f"<no logs available: {type(e).__name__}>"

    async def predict(
        self,
        endpoint: InferenceEndpoint,
        instances: list[list[float]],
    ) -> list:
        """Send a prediction request to a KServe endpoint.

        Args:
            endpoint: The inference endpoint to call
            instances: List of feature vectors

        Returns:
            List of predictions

        Raises:
            ValueError: If the endpoint is not ready
            httpx.HTTPStatusError: If the prediction request fails
        """
        if not endpoint.is_ready:
            raise ValueError(
                f"Endpoint {endpoint.name} is not ready (status={endpoint.status})"
            )

        client = await self._get_inference_client()
        predict_url = f"{endpoint.url}/v1/models/{endpoint.model_name}:predict"

        logger.info(f"Sending {len(instances)} instances to {endpoint.name}")
        resp = await client.post(predict_url, json={"instances": instances})

        if resp.status_code != 200:
            logger.warning(
                f"KServe prediction failed ({resp.status_code}): {resp.text[:500]}"
            )
            resp.raise_for_status()

        predictions = resp.json().get("predictions", [])
        logger.info(f"Received {len(predictions)} predictions from {endpoint.name}")
        return predictions

    def _parse_endpoint(self, data: dict) -> InferenceEndpoint:
        """Parse InferenceService CRD into InferenceEndpoint."""
        metadata = data.get("metadata", {})
        spec = data.get("spec", {})
        status = data.get("status", {})
        labels = metadata.get("labels", {})

        predictor = spec.get("predictor", {})
        model = predictor.get("model", {})
        framework = model.get("modelFormat", {}).get("name", "sklearn")

        conditions = status.get("conditions", [])
        endpoint_status = "UNKNOWN"
        status_reason = ""
        status_message = ""
        for c in conditions:
            if c.get("type") == "Ready":
                if c.get("status") == "True":
                    endpoint_status = "READY"
                elif c.get("status") == "False":
                    endpoint_status = "FAILED"
                else:
                    endpoint_status = "PENDING"
                status_reason = c.get("reason") or ""
                status_message = c.get("message") or ""
                break

        # Keep the conditions, not just the verdict they collapse to. FAILED on
        # its own is undiagnosable — a storage-initializer that could not fetch
        # models:/… and a predictor container crash-looping on unpickle look
        # identical — and by the time anyone reads the failure the ISVC has been
        # torn down, so the reason/message is not recoverable after the fact.
        parsed_conditions = [
            EndpointCondition(
                type=str(c.get("type", "")),
                status=str(c.get("status", "Unknown")),
                reason=str(c.get("reason", "") or ""),
                message=str(c.get("message", "") or ""),
            )
            for c in conditions
            if c.get("type")
        ]

        # For RawDeployment mode, use the in-cluster service URL since
        # the status URL uses the external ingressDomain (may be example.com).
        # Fall back to status URL for other deployment modes.
        name = metadata.get("name", "")
        annotations = metadata.get("annotations", {})
        status_url = status.get("url") or status.get("address", {}).get("url")
        if annotations.get("serving.kserve.io/deploymentMode") == "RawDeployment":
            url = f"http://{name}-predictor.{self._namespace}.svc.cluster.local"
        else:
            url = status_url

        created_at = None
        if metadata.get("creationTimestamp"):
            created_at = datetime.fromisoformat(
                metadata["creationTimestamp"].replace("Z", "+00:00")
            )

        # Read model metadata from ISVC annotations (fangorn.* keys set at deploy time)
        annotations = metadata.get("annotations", {})
        model_metadata = {
            k: v for k, v in annotations.items() if k.startswith("fangorn.")
        }

        return InferenceEndpoint(
            name=metadata.get("name", "unknown"),
            model_name=labels.get("fangorn.mlops/model-name", metadata.get("name", "")),
            model_version=labels.get("fangorn.mlops/model-version", ""),
            url=url,
            status=endpoint_status,
            status_reason=status_reason,
            status_message=status_message,
            framework=framework,
            workspace_id=labels.get("fangorn.mlops/workspace-id", ""),
            created_at=created_at,
            model_metadata=model_metadata,
            conditions=parsed_conditions,
        )

"""Workspace-label verification for KServe InferenceServices.

At invoke time we read the ISVC's ``fangorn.mlops/workspace-id`` label
and assert it matches the capability's stored ``workspace_id``. This
closes a privilege-escalation hole:

* Xylem's registry check gates discovery and the REST invoke path.
* Warden gates the MCP call at the gateway boundary.
* But the capability handler forwards to KServe directly by
  ``endpoint_name`` — if the ISVC was recreated with a different
  workspace label after the capability was registered (e.g. a
  redeploy gone sideways), the predict would target the wrong
  workspace's model and nothing else would notice.

The verifier is a thin, cached read of the ISVC's label. Failures are
fatal: we refuse to invoke rather than predict against an endpoint we
can't prove belongs to the caller's workspace.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.clients._k8s_auth import (
    _SA_TOKEN_PATH,
    create_k8s_client,
)
from fangorn.roots.mlops.training.clients._k8s_isvc import (
    delete_isvc,
    isvc_url,
    list_managed_isvcs,
)
from fangorn.roots.mlops.training.clients._k8s_list import list_all_items
from fangorn.roots.mlops.training.models.serving import SERVED_MODEL_ANNOTATION

_CORE_API = "/api/v1"
_WORKSPACE_LABEL = "fangorn.mlops/workspace-id"
# KServe puts it on every predictor pod, set to the InferenceService's name.
PREDICTOR_POD_LABEL = "serving.kserve.io/inferenceservice"


class EndpointVerificationError(Exception):
    """The ISVC doesn't match the capability's claimed workspace."""


@dataclass
class _CachedLabel:
    workspace_id: str | None
    fetched_at: float


class KServeEndpointVerifier:
    """Looks up an ISVC's ``fangorn.mlops/workspace-id`` label.

    Results are cached for ``cache_ttl_s`` to avoid hitting the K8s
    API on every predict call. Cache is per-instance; each worker pod
    gets its own.
    """

    def __init__(
        self,
        namespace: str,
        cache_ttl_s: float = 60.0,
        timeout: float = 10.0,
    ) -> None:
        self._namespace = namespace
        self._cache_ttl_s = cache_ttl_s
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._cache: dict[str, _CachedLabel] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client

        if _SA_TOKEN_PATH.exists():
            self._client = create_k8s_client(timeout=self._timeout)
        else:
            self._client = httpx.AsyncClient(
                base_url="http://localhost:8001",
                timeout=self._timeout,
            )
            logger.info("Endpoint verifier: local dev mode (kubectl proxy)")
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_workspace_id(self, endpoint_name: str) -> str | None:
        """Return the ISVC's ``fangorn.mlops/workspace-id`` label.

        Returns ``None`` when the label is absent (ISVC wasn't created
        by the platform training flow) — callers decide whether that's
        acceptable. Raises :class:`httpx.HTTPStatusError` if the ISVC
        doesn't exist.
        """
        cached = self._cache.get(endpoint_name)
        now = time.monotonic()
        if cached is not None and now - cached.fetched_at < self._cache_ttl_s:
            return cached.workspace_id

        client = await self._get_client()
        url = isvc_url(self._namespace, endpoint_name)
        resp = await client.get(url)
        if resp.status_code == 404:
            logger.warning(
                "ISVC lookup returned 404, retrying after 2s",
                endpoint=endpoint_name,
                namespace=self._namespace,
                url=url,
            )
            await asyncio.sleep(2.0)
            resp = await client.get(url)
            if resp.status_code == 404:
                logger.error(
                    "ISVC still 404 after retry — endpoint genuinely absent",
                    endpoint=endpoint_name,
                    namespace=self._namespace,
                )
            else:
                logger.info(
                    "ISVC appeared on retry — transient 404 resolved",
                    endpoint=endpoint_name,
                    status_code=resp.status_code,
                )
        resp.raise_for_status()
        body = resp.json()
        labels = body.get("metadata", {}).get("labels", {}) or {}
        ws = labels.get(_WORKSPACE_LABEL)
        self._cache[endpoint_name] = _CachedLabel(
            workspace_id=ws if isinstance(ws, str) and ws else None,
            fetched_at=now,
        )
        return self._cache[endpoint_name].workspace_id

    def invalidate(self, endpoint_name: str) -> None:
        """Drop a cache entry — used by :class:`_rebuild_tools_from_store`
        and by the delete handler so a deleted+recreated ISVC isn't
        served from a stale label."""
        self._cache.pop(endpoint_name, None)

    async def delete_inference_service(
        self, endpoint_name: str, expected_workspace_id: str
    ) -> bool:
        """Delete an ISVC the caller's workspace owns.

        Ownership is the same workspace-label check as invoke
        (``verify_belongs_to``), so a capability row or a DeleteEndpoint call can
        never delete another workspace's endpoint.

        Returns:
            True if the ISVC was deleted, False if it was already absent.

        Raises:
            EndpointVerificationError: The ISVC is not this workspace's, or its
                label could not be read.
            httpx.HTTPError: The K8s API refused the delete.
        """
        await self.verify_belongs_to(endpoint_name, expected_workspace_id)
        return await self.reap_inference_service(endpoint_name)

    async def reap_inference_service(self, endpoint_name: str) -> bool:
        """Delete an ISVC without checking its workspace.

        Only for the endpoint reaper, which acts on every workspace's unused
        endpoints. Everything a caller asks for goes through
        :meth:`delete_inference_service`. Both clear a finalizer that wedges
        the delete.

        Returns:
            True if the ISVC was deleted, False if it was already absent.

        Raises:
            httpx.HTTPError: The K8s API refused the delete.
        """
        client = await self._get_client()
        deleted = await delete_isvc(client, self._namespace, endpoint_name)
        self.invalidate(endpoint_name)
        if deleted:
            logger.info(
                "Deleted InferenceService",
                endpoint=endpoint_name,
                namespace=self._namespace,
            )
        return deleted

    async def list_managed_inference_services(self) -> list[dict]:
        """List every InferenceService the platform deployed, in every workspace.

        Raises:
            httpx.HTTPError: The K8s API could not answer.
        """
        client = await self._get_client()
        return await list_managed_isvcs(client, self._namespace)

    async def list_predictor_pods(self) -> list[dict]:
        """List every InferenceService's predictor pods.

        Raises:
            httpx.HTTPError: The K8s API could not answer.
        """
        client = await self._get_client()
        return await list_all_items(
            client,
            f"{_CORE_API}/namespaces/{self._namespace}/pods",
            label_selector=PREDICTOR_POD_LABEL,
        )

    async def served_model_uri(self, endpoint_name: str) -> str | None:
        """Return the exact model the endpoint serves, as Deploy stamped it.

        None when the ISVC is absent or carries no such annotation (an endpoint
        that serves only code, or one deployed before Deploy stamped it).

        Raises:
            httpx.HTTPError: The K8s API could not answer.
        """
        client = await self._get_client()
        resp = await client.get(isvc_url(self._namespace, endpoint_name))
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        annotations = (resp.json().get("metadata") or {}).get("annotations") or {}
        return annotations.get(SERVED_MODEL_ANNOTATION) or None

    async def serving_images(self, endpoint_name: str) -> list[dict[str, str]]:
        """List the images and pulled digests of the endpoint's ready containers.

        Replicas serving the same digest are listed once.

        Raises:
            httpx.HTTPError: The K8s API could not answer.
        """
        client = await self._get_client()
        pods = await list_all_items(
            client,
            f"{_CORE_API}/namespaces/{self._namespace}/pods",
            label_selector=f"{PREDICTOR_POD_LABEL}={endpoint_name}",
        )
        images: dict[tuple[str, str], dict[str, str]] = {}
        for pod in pods:
            for status in (pod.get("status") or {}).get("containerStatuses") or []:
                if status.get("ready") and status.get("imageID"):
                    key = (status.get("name", ""), status["imageID"])
                    images[key] = {
                        "container": key[0],
                        "image": status.get("image", ""),
                        "image_id": key[1],
                    }
        return [images[key] for key in sorted(images)]

    async def is_ready(self, endpoint_name: str) -> bool:
        """Return whether the ISVC reports ``Ready=True``.

        Read fresh rather than from the label cache, because readiness changes
        without the ISVC being recreated. A missing ISVC is not ready.

        Raises:
            httpx.HTTPError: The K8s API could not answer.
        """
        client = await self._get_client()
        url = isvc_url(self._namespace, endpoint_name)
        resp = await client.get(url)
        if resp.status_code == 404:
            return False
        resp.raise_for_status()
        conditions = (resp.json().get("status") or {}).get("conditions") or []
        return any(
            c.get("type") == "Ready" and c.get("status") == "True" for c in conditions
        )

    async def isvc_exists(self, endpoint_name: str) -> bool:
        """Return whether the ISVC object exists in the cluster.

        Distinguishes a genuinely-absent endpoint (404 — e.g. a test stub
        name, or an ISVC not created yet) from one that exists but isn't
        serving (created, but its predictor pod is CrashLooping). Register
        uses this to decide whether an unreachable smoke test is benign
        absence or a broken deployment. Raises nothing — any non-404 error
        is treated as "exists/unknown" (we don't want a transient K8s API
        hiccup to mask a real, present-but-broken endpoint).
        """
        client = await self._get_client()
        url = isvc_url(self._namespace, endpoint_name)
        try:
            resp = await client.get(url)
        except httpx.HTTPError as e:
            logger.warning(
                "ISVC existence check failed; assuming present",
                endpoint=endpoint_name,
                error=str(e),
            )
            return True
        return resp.status_code != 404

    async def verify_belongs_to(
        self,
        endpoint_name: str,
        expected_workspace_id: str,
    ) -> None:
        """Raise :class:`EndpointVerificationError` if the ISVC's label
        doesn't match ``expected_workspace_id``.

        An absent label counts as a mismatch — we refuse to serve from
        an ISVC that doesn't declare its owner.
        """
        try:
            actual = await self.get_workspace_id(endpoint_name)
        except httpx.HTTPStatusError as e:
            raise EndpointVerificationError(
                f"Could not verify endpoint {endpoint_name!r}: "
                f"K8s API returned {e.response.status_code}"
            ) from e
        if actual != expected_workspace_id:
            raise EndpointVerificationError(
                f"Endpoint {endpoint_name!r} workspace label "
                f"{actual!r} does not match the capability's "
                f"expected workspace {expected_workspace_id!r}. "
                "Refusing to invoke — the serving infrastructure "
                "may have drifted from the registered capability."
            )

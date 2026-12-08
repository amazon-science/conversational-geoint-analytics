"""InferenceService list and delete calls, shared by every roots server.

roots-mlops-training creates InferenceServices, roots-mlops-kserve reads them, and
roots-mlops-capabilities deletes them, so the selector for the ones the platform owns
and the delete that survives KServe's finalizer wedge are written once, here.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.clients._k8s_list import list_all_items

KSERVE_API = "/apis/serving.kserve.io/v1beta1"
MANAGED_SELECTOR = "app.kubernetes.io/managed-by=fangorn-mlops"
# KServe's controller removes its own finalizer moments after a delete, so a
# delete still unfinished this long after it began is wedged.
WEDGED_AFTER = timedelta(minutes=2)
_WORKSPACE_LABEL = "fangorn.mlops/workspace-id"
_CLEAR_FINALIZERS = b'{"metadata":{"finalizers":[]}}'


def isvc_url(namespace: str, name: str) -> str:
    """The API path of one InferenceService."""
    return f"{KSERVE_API}/namespaces/{namespace}/inferenceservices/{name}"


async def list_managed_isvcs(
    client: httpx.AsyncClient, namespace: str, *, workspace_id: str | None = None
) -> list[dict[str, Any]]:
    """List every InferenceService the platform deployed, every page of it.

    Args:
        client: Authenticated Kubernetes API client.
        namespace: Namespace holding the InferenceServices.
        workspace_id: Only this workspace's, when given.

    Returns:
        The raw InferenceService objects.

    Raises:
        httpx.HTTPStatusError: The API server refused a page.
    """
    selector = MANAGED_SELECTOR
    if workspace_id:
        selector += f",{_WORKSPACE_LABEL}={workspace_id}"
    return await list_all_items(
        client,
        f"{KSERVE_API}/namespaces/{namespace}/inferenceservices",
        label_selector=selector,
    )


async def delete_isvc(client: httpx.AsyncClient, namespace: str, name: str) -> bool:
    """Delete an InferenceService, clearing finalizers that have wedged the delete.

    KServe's controller holds a finalizer on every InferenceService and removes
    it shortly after a delete. Its validating webhook can reject that removal
    (e.g. "deploymentMode cannot be changed from Standard to RawDeployment" on a
    drifted InferenceService), which leaves the object in Terminating with its
    predictor pod still running. A delete that finds the object still
    terminating more than :data:`WEDGED_AFTER` after its first delete clears the
    finalizers, as ``kubectl patch ... finalizers []`` would. A fresh delete is
    left to the controller, so deleting again later clears a real wedge: the
    endpoint reaper re-deletes an unused endpoint that is still terminating.

    Args:
        client: Authenticated Kubernetes API client.
        namespace: Namespace holding the InferenceService.
        name: The InferenceService to delete.

    Returns:
        True if it was deleted or is being deleted, False if it was absent.

    Raises:
        httpx.HTTPStatusError: The API server refused the delete.
    """
    url = isvc_url(namespace, name)
    resp = await client.delete(url)
    if resp.status_code == 404:
        return False
    resp.raise_for_status()
    await _clear_finalizers_if_wedged(client, url, name)
    return True


def parse_k8s_time(value: object) -> datetime | None:
    """A Kubernetes RFC 3339 timestamp, or None when absent or unreadable."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


async def _clear_finalizers_if_wedged(
    client: httpx.AsyncClient, url: str, name: str
) -> None:
    """Strip the finalizers of an InferenceService stuck terminating.

    Best-effort. A read the API server refuses is left alone rather than
    masking a real error.
    """
    resp = await client.get(url)
    if resp.status_code >= 400:
        return
    metadata = resp.json().get("metadata") or {}
    deleting_since = parse_k8s_time(metadata.get("deletionTimestamp"))
    if (
        not metadata.get("finalizers")
        or deleting_since is None
        or datetime.now(UTC) - deleting_since < WEDGED_AFTER
    ):
        return
    logger.warning(
        "InferenceService wedged in Terminating; clearing finalizers",
        name=name,
        deleting_since=deleting_since.isoformat(),
    )
    patch = await client.patch(
        url,
        content=_CLEAR_FINALIZERS,
        headers={"Content-Type": "application/merge-patch+json"},
    )
    if patch.status_code not in (200, 404):
        logger.warning(
            "Could not clear InferenceService finalizers",
            name=name,
            status=patch.status_code,
        )


__all__ = [
    "KSERVE_API",
    "MANAGED_SELECTOR",
    "WEDGED_AFTER",
    "delete_isvc",
    "isvc_url",
    "list_managed_isvcs",
    "parse_k8s_time",
]

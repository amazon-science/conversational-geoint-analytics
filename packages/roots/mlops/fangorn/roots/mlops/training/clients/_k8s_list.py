"""Paginated Kubernetes list requests for httpx clients."""

from typing import Any

import httpx

# Page size for list calls. The API server caps a page at this many items and
# returns ``metadata.continue`` when more remain.
K8S_LIST_PAGE_SIZE = 100


async def list_all_items(
    client: httpx.AsyncClient,
    url: str,
    *,
    label_selector: str,
    page_size: int = K8S_LIST_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """List every object at ``url``, following ``metadata.continue``.

    Args:
        client: Authenticated Kubernetes API client.
        url: Collection URL (e.g. ``.../namespaces/ns/inferenceservices``).
        label_selector: Kubernetes label selector applied to every page.
        page_size: Maximum items requested per page.

    Returns:
        The ``items`` of every page, in API order.

    Raises:
        httpx.HTTPStatusError: When any page request fails.
    """
    items: list[dict[str, Any]] = []
    params: dict[str, Any] = {"labelSelector": label_selector, "limit": page_size}
    while True:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        body = resp.json()
        items.extend(body.get("items", []))
        token = (body.get("metadata") or {}).get("continue")
        if not token:
            return items
        params = {**params, "continue": token}

"""Tests that InferenceService listing follows the Kubernetes continue token.

The kserve and mlops servers used to list at most 100 and 50
InferenceServices respectively and ignore ``metadata.continue``, so larger
workspaces silently saw a partial (and mutually inconsistent) list.
"""

from __future__ import annotations

import httpx
import pytest

from fangorn.roots.mlops.kserve.clients.kserve import KServeInferenceClient
from fangorn.roots.mlops.training.clients._k8s_list import K8S_LIST_PAGE_SIZE
from fangorn.roots.mlops.training.clients.kserve_client import KServeClient

_TOTAL = 2 * K8S_LIST_PAGE_SIZE + 7


def _isvc(i: int) -> dict:
    return {
        "metadata": {
            "name": f"mlops-serve-{i}",
            "namespace": "test-ns",
            "labels": {
                "app.kubernetes.io/managed-by": "fangorn-mlops",
                "fangorn.mlops/workspace-id": "ws-a",
            },
        },
        "spec": {"predictor": {"model": {"modelFormat": {"name": "sklearn"}}}},
        "status": {},
    }


def _paged_api(requests: list[httpx.Request]) -> httpx.AsyncClient:
    """A fake API server paging ``_TOTAL`` items by the requested ``limit``."""

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        limit = int(request.url.params["limit"])
        start = int(request.url.params.get("continue", "0"))
        end = min(start + limit, _TOTAL)
        metadata = {"continue": str(end)} if end < _TOTAL else {}
        return httpx.Response(
            200,
            json={"items": [_isvc(i) for i in range(start, end)], "metadata": metadata},
        )

    return httpx.AsyncClient(
        base_url="https://k8s", transport=httpx.MockTransport(handler)
    )


class TestListFollowsContinue:
    @pytest.mark.asyncio
    async def test_kserve_list_endpoints_returns_every_page(self):
        requests: list[httpx.Request] = []
        client = KServeInferenceClient(namespace="test-ns")
        client._k8s_client = _paged_api(requests)

        endpoints = await client.list_endpoints(workspace_id="ws-a")

        assert [e.name for e in endpoints] == [
            f"mlops-serve-{i}" for i in range(_TOTAL)
        ]
        assert len(requests) == 3
        assert all(
            "fangorn.mlops/workspace-id=ws-a" in r.url.params["labelSelector"]
            for r in requests
        )
        await client.close()

    @pytest.mark.asyncio
    async def test_mlops_list_inference_services_returns_every_page(self):
        requests: list[httpx.Request] = []
        client = KServeClient(namespace="test-ns")
        client._client = _paged_api(requests)

        endpoints = await client.list_inference_services(workspace_id="ws-a")

        assert len(endpoints) == _TOTAL
        assert len(requests) == 3

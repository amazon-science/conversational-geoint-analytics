"""Thin HTTP client for KServe predictor endpoints.

Capability invocation is a direct HTTP POST to the in-cluster predictor
DNS name — no dataset resolution, no gateway hop. The URL formula
follows KServe's RawDeployment convention (mirrored from
``fangorn.roots.mlops.kserve.clients.kserve``) and is deterministic given the
``endpoint_name`` and namespace.

The ``model_name`` path segment matches the InferenceService's
``metadata.name`` (== ``endpoint_name`` in our deployment). KServe's
built-in runtimes default their served model name to the ISVC name
when ``predictor.model.name`` is unset, which is the case for every
platform-produced ISVC (see ``roots-mlops-training`` ``create_inference_service``).
Passing the MLflow *registered-model* name here produces a 404 from
KServe — MLflow-side names are for registry operations, not the
predict URL.

This client is framework-agnostic: it forwards ``(body, content_type)``
pairs unchanged. Wire-shaping (turning an agent's MCP call into a
KServe v1 ``instances`` envelope, or a raw bytes POST, or a plain text
body) lives in :mod:`fangorn.roots.mlops.common.capability_transport` — the client
is the final hop, not the policy layer.
"""

from __future__ import annotations

from typing import Any

import httpx

from fangorn.heartwood.logging import logger

# Callers own retries (``predict_until_ready``), so each connect attempt is short.
_CONNECT_TIMEOUT_S = 1.0


class KServePredictClient:
    """Stateless wrapper around ``httpx.AsyncClient`` for predict calls."""

    def __init__(self, namespace: str, timeout: float = 120.0):
        self._namespace = namespace
        self._timeout = timeout
        # Reuse one client across calls so connection pooling works.
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=_CONNECT_TIMEOUT_S),
        )

    async def close(self) -> None:
        await self._client.aclose()

    def predict_url(self, endpoint_name: str) -> str:
        """Construct the in-cluster predict URL.

        The predictor's Kubernetes Service is named
        ``{endpoint_name}-predictor`` by KServe convention in
        RawDeployment mode. The ``/v1/models/{name}`` path segment is
        the served model name, which KServe defaults to the ISVC's
        ``metadata.name`` — the same ``endpoint_name``.
        """
        return (
            f"http://{endpoint_name}-predictor.{self._namespace}"
            f".svc.cluster.local/v1/models/{endpoint_name}:predict"
        )

    async def predict(
        self,
        endpoint_name: str,
        body: Any,
        content_type: str = "application/json",
    ) -> dict[str, Any] | list[Any] | bytes:
        """POST an already-wire-shaped body to the endpoint's predictor.

        The transport layer (``fangorn.roots.mlops.common.capability_transport``) owns
        wire-shaping: it picked the body and the content-type based on
        the capability's ``kind``. This client only cares about getting
        bytes on the wire and decoding the response.

        * ``application/json`` (the default) → ``json=body`` so httpx
          serialises the dict.
        * Any other content-type (e.g. ``application/octet-stream`` for
          ``kind=bytes``) → ``content=body`` so httpx sends the raw
          bytes/string unchanged.

        The response is returned as JSON if the server advertises
        ``application/json``, otherwise as raw ``bytes``. Transport's
        ``from_wire`` normalises either back to a JSON-friendly shape.

        Raises:
            httpx.HTTPStatusError: On non-2xx responses.
            httpx.TimeoutException: On timeout.
        """
        url = self.predict_url(endpoint_name)
        logger.info(
            f"Capability predict → {endpoint_name}",
            endpoint=endpoint_name,
            url=url,
            content_type=content_type,
        )
        if content_type == "application/json":
            resp = await self._client.post(url, json=body)
        else:
            resp = await self._client.post(
                url,
                content=body,
                headers={"Content-Type": content_type},
            )
        resp.raise_for_status()
        response_ct = (resp.headers.get("content-type") or "").lower()
        if "json" in response_ct:
            return resp.json()
        return resp.content

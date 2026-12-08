"""Kubernetes Job client for ML training.

Manages training Jobs via the K8s batch API — bare Jobs, one per
single-step training run.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.clients._k8s_auth import create_k8s_client


class JobClient:
    """Client for Kubernetes batch/v1 Jobs via K8s API."""

    BATCH_API = "/apis/batch/v1"
    CORE_API = "/api/v1"

    def __init__(
        self,
        namespace: str = "fangorn-mlops",
        timeout: float = 30.0,
        sa_token_path: str = "/var/run/secrets/kubernetes.io/serviceaccount/token",
        ca_cert_path: str = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
        api_url: str = "https://kubernetes.default.svc",
        local_proxy_url: str = "http://localhost:8001",
    ) -> None:
        self._namespace = namespace
        self._timeout = timeout
        self._sa_token_path = Path(sa_token_path)
        self._ca_cert_path = Path(ca_cert_path)
        self._api_url = api_url
        self._local_proxy_url = local_proxy_url
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the HTTP client with in-cluster auth."""
        if self._client is not None:
            return self._client

        if self._sa_token_path.exists():
            self._client = create_k8s_client(
                api_url=self._api_url,
                token_path=self._sa_token_path,
                ca_path=self._ca_cert_path,
                timeout=self._timeout,
            )
        else:
            self._client = httpx.AsyncClient(
                base_url=self._local_proxy_url,
                headers={"Content-Type": "application/json"},
                timeout=self._timeout,
            )
            logger.info("JobClient: local dev mode (kubectl proxy)")

        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def create_job(self, manifest: dict) -> dict:
        """Create a Kubernetes Job."""
        client = await self._get_client()
        url = f"{self.BATCH_API}/namespaces/{self._namespace}/jobs"
        resp = await client.post(url, json=manifest)
        if resp.status_code >= 400:
            logger.error(f"Job creation failed ({resp.status_code}): {resp.text[:500]}")
        resp.raise_for_status()
        return resp.json()

    async def get_job(self, name: str) -> dict:
        """Get Job status."""
        client = await self._get_client()
        url = f"{self.BATCH_API}/namespaces/{self._namespace}/jobs/{name}"
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()

    async def list_pods(self, job_name: str) -> list[dict]:
        """List the Job's pods."""
        client = await self._get_client()
        resp = await client.get(
            f"{self.CORE_API}/namespaces/{self._namespace}/pods",
            params={"labelSelector": f"job-name={job_name}"},
        )
        resp.raise_for_status()
        return resp.json().get("items", [])

    async def get_pod_logs(
        self, job_name: str, container: str = "main", tail: int = 50
    ) -> str:
        """Get logs from the Job's pod."""
        client = await self._get_client()

        pods = await self.list_pods(job_name)
        if not pods:
            return ""

        pod_name = pods[0]["metadata"]["name"]
        log_url = (
            f"{self.CORE_API}/namespaces/{self._namespace}/pods/{pod_name}/log"
            f"?container={container}&tailLines={tail}"
        )
        log_resp = await client.get(log_url)
        if log_resp.status_code == 400:
            return ""
        log_resp.raise_for_status()
        return log_resp.text

    async def delete_job(self, name: str) -> None:
        """Delete a Job and its pods."""
        client = await self._get_client()
        url = (
            f"{self.BATCH_API}/namespaces/{self._namespace}/jobs/{name}"
            "?propagationPolicy=Background"
        )
        resp = await client.delete(url)
        if resp.status_code != 404:
            resp.raise_for_status()

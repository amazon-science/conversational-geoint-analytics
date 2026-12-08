"""Shared Kubernetes in-cluster authentication for httpx clients."""

from pathlib import Path

import httpx

_SA_TOKEN_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
_SA_CA_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")


class ServiceAccountAuth(httpx.Auth):
    """httpx Auth that re-reads the projected SA token on each request.

    EKS projected tokens rotate on disk every ~1h. Reading fresh on each
    request eliminates stale-token 401s without manual refresh timers.
    """

    def __init__(self, token_path: Path = _SA_TOKEN_PATH) -> None:
        self._token_path = token_path

    def auth_flow(self, request: httpx.Request):
        token = self._token_path.read_text().strip()
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


def create_k8s_client(
    *,
    api_url: str = "https://kubernetes.default.svc",
    token_path: Path = _SA_TOKEN_PATH,
    ca_path: Path = _SA_CA_PATH,
    timeout: float = 30.0,
) -> httpx.AsyncClient:
    """Create an httpx client authenticated to the in-cluster K8s API."""
    return httpx.AsyncClient(
        base_url=api_url,
        auth=ServiceAccountAuth(token_path),
        headers={"Content-Type": "application/json"},
        verify=str(ca_path),
        timeout=timeout,
    )

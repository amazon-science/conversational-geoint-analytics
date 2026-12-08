"""Kubernetes TokenReview validation for service-to-service authentication.

Lets an in-cluster service prove its identity to Warden by presenting its
projected ServiceAccount token, instead of holding an IdP client secret.
Warden submits the token to the cluster's TokenReview API; the API server
validates the signature and returns the authenticated ServiceAccount username
(``system:serviceaccount:<namespace>:<name>``) and the audiences the token was
bound to.

Warden authenticates to the API server with its own in-cluster ServiceAccount
token (mounted at the standard path); its ServiceAccount must hold the
``system:auth-delegator`` ClusterRole to create TokenReviews.

This deliberately uses httpx (already a Warden dependency) against the API
server rather than pulling in the full ``kubernetes`` client.
"""

from __future__ import annotations

from pathlib import Path

import httpx
from pydantic import BaseModel

from fangorn.heartwood.logging import logger

# Standard in-cluster locations for the pod's own SA token and the cluster CA.
_SA_TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"  # nosec B105 -- file path, not a secret value
_CA_CERT_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"


class TokenReviewError(Exception):
    """Raised when a TokenReview cannot be performed (infrastructure failure)."""


class ServiceAccountIdentity(BaseModel):
    """Authenticated identity returned by a successful TokenReview."""

    username: str
    """Fully-qualified SA username, e.g. system:serviceaccount:fangorn-platform:fangorn-platform."""

    audiences: list[str]
    """Audiences the presented token was validated against."""


class TokenReviewValidator:
    """Validates projected ServiceAccount tokens via the Kubernetes TokenReview API.

    Args:
        api_url: In-cluster Kubernetes API server base URL.
        audience: Audience the caller token must be bound to.
        sa_token_path: Path to Warden's own SA token (overridable for tests).
        ca_cert_path: Path to the cluster CA bundle (overridable for tests).
    """

    def __init__(
        self,
        *,
        api_url: str,
        audience: str,
        sa_token_path: str = _SA_TOKEN_PATH,
        ca_cert_path: str = _CA_CERT_PATH,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._audience = audience
        self._sa_token_path = sa_token_path
        self._ca_cert_path = ca_cert_path

    def _api_credentials(self) -> tuple[str, str | bool]:
        """Read Warden's own SA token and resolve the CA bundle for TLS.

        Returns (bearer_token, verify) where verify is the CA path or False.
        """
        token = Path(self._sa_token_path).read_text().strip()
        verify: str | bool = (
            self._ca_cert_path if Path(self._ca_cert_path).exists() else True
        )
        return token, verify

    async def validate(self, sa_token: str) -> ServiceAccountIdentity | None:
        """Validate a presented ServiceAccount token.

        Submits a TokenReview with the configured audience. Returns the
        authenticated identity if the API server confirms the token is valid
        AND bound to the required audience; returns None if the token is
        rejected (not authenticated or wrong audience).

        Raises:
            TokenReviewError: If the review cannot be performed (cannot read
                Warden's own credentials, API server unreachable, or a
                non-success API response). Callers fail closed.
        """
        try:
            api_token, verify = self._api_credentials()
        except OSError as e:
            raise TokenReviewError(
                f"Cannot read in-cluster ServiceAccount credentials: {e}"
            ) from e

        review = {
            "apiVersion": "authentication.k8s.io/v1",
            "kind": "TokenReview",
            "spec": {"token": sa_token, "audiences": [self._audience]},
        }
        url = f"{self._api_url}/apis/authentication.k8s.io/v1/tokenreviews"

        try:
            async with httpx.AsyncClient(verify=verify, timeout=10.0) as client:
                response = await client.post(
                    url,
                    json=review,
                    headers={"Authorization": f"Bearer {api_token}"},
                )
                response.raise_for_status()
                result = response.json()
        except httpx.HTTPStatusError as e:
            raise TokenReviewError(
                f"TokenReview API returned {e.response.status_code}"
            ) from e
        except httpx.HTTPError as e:
            raise TokenReviewError(f"TokenReview request failed: {e}") from e

        status = result.get("status", {})

        # An 'error' field means the review itself failed (e.g. audience not
        # allowed for the token); treat as rejection, not infra failure.
        if status.get("error"):
            logger.warning(f"TokenReview rejected token: {status['error']}")
            return None

        if not status.get("authenticated"):
            return None

        # Defense-in-depth: the API server already enforced the requested
        # audience, but verify it is reflected in the response.
        audiences = status.get("audiences", []) or []
        if self._audience not in audiences:
            logger.warning(
                f"TokenReview token missing required audience "
                f"{self._audience!r} (got {audiences})"
            )
            return None

        username = status.get("user", {}).get("username", "")
        if not username:
            return None

        return ServiceAccountIdentity(username=username, audiences=audiences)

"""JWT/KMS authentication provider.

Generates JWT tokens signed by an AWS KMS asymmetric key.
Signs with sync boto3 in a thread executor to avoid aioboto3 signature issues.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import TYPE_CHECKING

import boto3

from fangorn.heartwood.logging import logger
from fangorn.roots.connectors.opensearch.models.exceptions import OpenSearchAuthError

if TYPE_CHECKING:
    from fangorn.roots.connectors.opensearch.config import OpenSearchConfig


def _base64url_encode(data: bytes) -> str:
    """Base64url encode without padding (per JWT spec)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


_KEY_SPEC_TO_ALG = {
    "ECC_NIST_P256": "ES256",
    "ECC_NIST_P384": "ES384",
    "ECC_NIST_P521": "ES512",
    "RSA_2048": "RS256",
    "RSA_3072": "RS384",
    "RSA_4096": "RS512",
}

_ALG_TO_SIGNING_ALGORITHM = {
    "ES256": "ECDSA_SHA_256",
    "ES384": "ECDSA_SHA_384",
    "ES512": "ECDSA_SHA_512",
    "RS256": "RSASSA_PKCS1_V1_5_SHA_256",
    "RS384": "RSASSA_PKCS1_V1_5_SHA_384",
    "RS512": "RSASSA_PKCS1_V1_5_SHA_512",
}


class JwtKmsAuth:
    """Auth provider that generates JWT tokens signed by AWS KMS.

    Uses sync boto3 in a thread executor — aioboto3's KMS Sign
    produces signatures that some API Gateway authorizers reject.

    Args:
        config: OpenSearch connector configuration with KMS settings.
    """

    def __init__(self, config: OpenSearchConfig):
        self._kms_key_alias = config.kms_key_alias
        self._region = config.kms_region
        self._subject = config.jwt_subject
        self._issuer = config.jwt_issuer
        self._dn = config.jwt_dn
        self._clearance = config.jwt_clearance
        self._compartments = config.jwt_compartments
        self._visas = config.jwt_visas
        self._token_expiry_seconds = config.token_expiry_seconds
        self._aws_access_key_id = config.aws_access_key_id
        self._aws_secret_access_key = config.aws_secret_access_key.get_secret_value()
        self._aws_session_token = config.aws_session_token.get_secret_value()

        self._cached_token: str | None = None
        self._token_expiry: float = 0.0
        self._alg: str | None = None

        logger.debug("JWT/KMS auth provider initialized")

    async def get_auth_headers(self) -> dict[str, str]:
        """Return authorization header with a fresh or cached JWT."""
        # Return cached token if still valid (with 60s buffer)
        if self._cached_token and time.time() < (self._token_expiry - 60):
            return {"authorization": f"Bearer {self._cached_token}"}

        logger.debug("Generating new JWT token via KMS")
        loop = asyncio.get_event_loop()
        token = await loop.run_in_executor(None, self._generate_token_sync)
        self._cached_token = token
        self._token_expiry = time.time() + self._token_expiry_seconds
        return {"authorization": f"Bearer {token}"}

    def _generate_token_sync(self) -> str:
        """Generate a JWT signed by KMS (runs in thread executor).

        Returns:
            Signed JWT string.

        Raises:
            OpenSearchAuthError: If KMS operations fail.
        """
        try:
            kms = boto3.client(
                "kms",
                region_name=self._region,
                aws_access_key_id=self._aws_access_key_id or None,
                aws_secret_access_key=self._aws_secret_access_key or None,
                aws_session_token=self._aws_session_token or None,
            )

            # Determine key algorithm on first call
            if not self._alg:
                key_info = kms.describe_key(KeyId=self._kms_key_alias)
                key_spec = key_info["KeyMetadata"].get(
                    "KeySpec", key_info["KeyMetadata"].get("CustomerMasterKeySpec")
                )
                self._alg = _KEY_SPEC_TO_ALG.get(key_spec)
                if not self._alg:
                    raise OpenSearchAuthError(
                        f"Unsupported KMS key spec: {key_spec}. "
                        f"Supported: {list(_KEY_SPEC_TO_ALG.keys())}"
                    )

            # Build JWT header and payload with default json.dumps formatting
            header = {"alg": self._alg, "typ": "JWT"}
            header_b64 = _base64url_encode(json.dumps(header).encode())

            now = int(time.time())
            payload: dict = {
                "sub": self._subject,
                "iss": self._issuer,
                "iat": now,
                "exp": now + self._token_expiry_seconds,
            }
            # Add optional ABAC claims if configured
            if self._dn:
                payload["DN"] = self._dn
            if self._clearance:
                payload["Clearance"] = self._clearance
            if self._compartments:
                payload["Compartments"] = self._compartments
            if self._visas:
                payload["Visas"] = self._visas

            payload_b64 = _base64url_encode(json.dumps(payload).encode())

            signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
            signing_algorithm = _ALG_TO_SIGNING_ALGORITHM[self._alg]

            sign_response = kms.sign(
                KeyId=self._kms_key_alias,
                Message=signing_input,
                MessageType="RAW",
                SigningAlgorithm=signing_algorithm,
            )

            signature_b64 = _base64url_encode(sign_response["Signature"])
            return f"{header_b64}.{payload_b64}.{signature_b64}"

        except OpenSearchAuthError:
            raise
        except Exception as e:
            raise OpenSearchAuthError(f"Failed to generate JWT: {e}") from e

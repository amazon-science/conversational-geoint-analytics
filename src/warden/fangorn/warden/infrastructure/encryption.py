"""KMS token encryption for OAuth tokens stored in the accounts table.

Encrypts access_token, refresh_token, id_token before PostgreSQL write
and decrypts on read. Uses AWS KMS via boto3.

Configuration:
    WARDEN_TOKEN_ENCRYPTION_KEY_ARN — full KMS key ARN (the region is derived
        from it, so an alias or bare key id is not supported). If not set:
        - Default: tokens stored in plaintext (logged as warning)
        - WARDEN_REQUIRE_TOKEN_ENCRYPTION=true: raises on startup
"""

from __future__ import annotations

import base64
import os

import boto3

from fangorn.heartwood.logging import logger


def _region_from_arn(key_arn: str) -> str | None:
    """Extract the region from a KMS key ARN.

    ``arn:<partition>:kms:<region>:<account>:key/<id>`` → ``<region>`` (index 3,
    independent of partition — aws / aws-cn / aws-us-gov). Returns None for a
    bare key id / alias / anything that isn't a full ARN — the caller decides
    what an unreadable region means.
    """
    parts = key_arn.split(":")
    if len(parts) >= 4 and parts[0] == "arn" and parts[3]:
        return parts[3]
    return None


class TokenEncryption:
    """Encrypts and decrypts OAuth tokens via AWS KMS."""

    TOKEN_FIELDS = frozenset({"access_token", "refresh_token", "id_token"})

    def __init__(self, key_arn: str, region: str | None = None):
        self._key_arn = key_arn
        # The KMS client MUST target the key's own region. A full key ARN
        # carries it (arn:aws:kms:<region>:<acct>:key/<id>), so derive it from
        # the ARN rather than trusting AWS_REGION — the pod's ambient region
        # (Bedrock/S3) is frequently different, and a mismatch makes KMS reject
        # the ARN with "NotFoundException: Invalid arn <region>". No ambient
        # fallback — a region we cannot read from the ARN is a misconfiguration.
        resolved_region = region or _region_from_arn(key_arn)
        if not resolved_region:
            raise ValueError(
                f"Cannot resolve the KMS region from key_arn={key_arn!r}. Use a "
                "full key ARN (arn:aws:kms:<region>:...); an alias or bare key id "
                "carries no region."
            )
        self._client = boto3.client("kms", region_name=resolved_region)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext string. Returns base64-encoded ciphertext."""
        if not plaintext:
            return plaintext
        response = self._client.encrypt(
            KeyId=self._key_arn,
            Plaintext=plaintext.encode("utf-8"),
        )
        return base64.b64encode(response["CiphertextBlob"]).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str | None:
        """Decrypt a base64-encoded ciphertext. Returns plaintext or None on failure."""
        if not ciphertext:
            return ciphertext
        try:
            response = self._client.decrypt(
                CiphertextBlob=base64.b64decode(ciphertext),
            )
            return response["Plaintext"].decode("utf-8")
        except Exception as e:
            logger.warning(f"Token decryption failed (key rotated or corrupted?): {e}")
            return None


_instance: TokenEncryption | None = None


def get_token_encryption() -> TokenEncryption | None:
    """Get the singleton TokenEncryption instance.

    Returns None if WARDEN_TOKEN_ENCRYPTION_KEY_ARN is not configured
    (acceptable in development, not in production).
    """
    global _instance  # noqa: PLW0603
    if _instance is not None:
        return _instance

    key_arn = os.environ.get("WARDEN_TOKEN_ENCRYPTION_KEY_ARN")
    if not key_arn:
        require = (
            os.environ.get("WARDEN_REQUIRE_TOKEN_ENCRYPTION", "").lower() == "true"
        )
        if require:
            raise RuntimeError(
                "WARDEN_TOKEN_ENCRYPTION_KEY_ARN is required when WARDEN_REQUIRE_TOKEN_ENCRYPTION=true"
            )
        logger.warning(
            "WARDEN_TOKEN_ENCRYPTION_KEY_ARN not set — tokens stored in plaintext"
        )
        return None

    _instance = TokenEncryption(key_arn)
    return _instance

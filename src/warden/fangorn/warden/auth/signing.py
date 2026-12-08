"""EC P-256 JWT signing for Warden execution tokens.

Execution tokens are ES256 JWTs signed by Warden that carry scopes,
workspace binding, and delegation context. They are self-contained:
downstream services can verify them locally without a network call
to Warden (unlike Keycloak JWTs which require JWKS fetching).

Claims use a ``warden:`` namespace prefix to avoid collision with
Keycloak/Cognito standard claims.
"""

from datetime import UTC, datetime

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
)

from fangorn.heartwood.logging import logger

WARDEN_ISSUER = "warden"
"""``iss`` of every Warden-signed execution token."""


class TokenSigner:
    """Signs and verifies Warden execution tokens (ES256 JWTs).

    Args:
        private_key_pem: PEM-encoded EC P-256 private key.
            If None, generates an ephemeral key (tokens won't survive restarts).
    """

    def __init__(
        self,
        private_key_pem: str | None = None,
        *,
        require_signing_key: bool = False,
    ) -> None:
        if private_key_pem is not None:
            self._private_key = load_pem_private_key(
                private_key_pem.encode(), password=None
            )
        elif require_signing_key:
            raise ValueError(
                "WARDEN_SIGNING_KEY_PEM is required when require_signing_key=True. "
                "Set the environment variable or disable require_signing_key "
                "for local development."
            )
        else:
            logger.warning(
                "TokenSigner using ephemeral signing key — execution tokens will "
                "not survive pod restarts. Set WARDEN_SIGNING_KEY_PEM for production."
            )
            self._private_key = ec.generate_private_key(ec.SECP256R1())
        self._public_key = self._private_key.public_key()

    def sign(
        self,
        subject: str,
        workspace_id: str,
        scopes: list[str],
        ttl_seconds: int = 3600,
        *,
        delegate_id: str | None = None,
        execution_id: str | None = None,
        interactive: bool = False,
    ) -> str:
        """Sign an execution token.

        Args:
            subject: Principal identifier (e.g. "service:roots-mlops-training").
            workspace_id: Bound workspace for write access.
            scopes: Granted scopes (e.g. ["service", "mlflow:read"]).
            ttl_seconds: Token lifetime in seconds (default 1 hour).
            delegate_id: Agent/service acting on behalf of the principal.
            execution_id: The caller's own id for the run this token authorizes,
                carried so every ``/authorize`` decision the run makes audits
                under one id instead of a fresh per-call one. Only the
                privileged scheduled-execution mint sets it; it is an audit
                anchor and never an input to an authorization decision.
            interactive: True when a human is behind this token — i.e. it was
                exchanged from a live browser session, not minted for a
                scheduled or delegated run. Marks the token as eligible for
                platform-role re-resolution at ``/authorize``; it carries no
                authority itself, so the claim cannot grant anything on its own.
                Defaults False, so every unattended path stays unprivileged
                without having to say so.

        Returns:
            ES256-signed JWT string.
        """
        now = datetime.now(UTC)
        claims: dict = {
            "sub": subject,
            "iss": WARDEN_ISSUER,
            "aud": "fangorn-platform",
            "iat": int(now.timestamp()),
            "exp": int(now.timestamp()) + ttl_seconds,
            "warden:workspace_id": workspace_id,
            "warden:scopes": scopes,
        }
        if delegate_id is not None:
            claims["warden:delegate_id"] = delegate_id
        if execution_id is not None:
            claims["warden:execution_id"] = execution_id
        if interactive:
            claims["warden:interactive"] = True

        return jwt.encode(claims, self._private_key, algorithm="ES256")

    def verify(self, token: str) -> dict:
        """Verify an execution token and return decoded claims.

        Args:
            token: ES256 JWT string.

        Returns:
            Decoded claims dictionary.

        Raises:
            jwt.InvalidTokenError: If signature is invalid, token is expired, etc.
        """
        return jwt.decode(
            token,
            self._public_key,
            algorithms=["ES256"],
            issuer=WARDEN_ISSUER,
            audience="fangorn-platform",
        )

    @property
    def public_pem(self) -> str:
        """PEM-encoded public key for future JWKS endpoint."""
        return self._public_key.public_bytes(
            Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
        ).decode()

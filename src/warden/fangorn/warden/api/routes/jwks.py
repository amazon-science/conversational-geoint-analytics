"""JWKS endpoint for Warden's ES256 signing key.

Publishes the public key used to sign Warden execution tokens. Primary
consumers are platform-internal (ext_authz, service-to-service verification).

For partner federation where a shared IDP exists, partners validate raw IDP
JWTs via the shared IDP's JWKS — not this endpoint. See
docs/adrs/2026/q2/token-boundary-and-partner-federation.md.

This endpoint enables a future purpose-scoped assertion flow (Phase 2 of the
outbound identity roadmap) where Warden mints audience-restricted tokens for
partners who explicitly trust Fangorn's signing key.
"""

import base64

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from fastapi import APIRouter, Request

router = APIRouter(prefix="/.well-known", tags=["jwks"])


@router.get("/jwks.json")
async def get_jwks(request: Request) -> dict:
    """JWKS document for Warden's execution token signing key."""
    signer = request.app.state.token_signer
    public_key_pem = signer.public_pem

    key = load_pem_public_key(public_key_pem.encode())
    public_numbers = key.public_numbers()

    x = (
        base64
        .urlsafe_b64encode(public_numbers.x.to_bytes(32, "big"))
        .rstrip(b"=")
        .decode()
    )
    y = (
        base64
        .urlsafe_b64encode(public_numbers.y.to_bytes(32, "big"))
        .rstrip(b"=")
        .decode()
    )

    return {
        "keys": [
            {
                "kty": "EC",
                "use": "sig",
                "crv": "P-256",
                "kid": "warden-execution-token",
                "x": x,
                "y": y,
                "alg": "ES256",
            }
        ]
    }

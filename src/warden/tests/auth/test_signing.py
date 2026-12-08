"""Tests for Warden execution token signing and verification."""

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)

from fangorn.warden.auth.signing import TokenSigner


@pytest.fixture
def signer():
    return TokenSigner()


@pytest.fixture
def pem_key():
    """Generate a PEM-encoded EC P-256 private key."""
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()


class TestSignAndVerify:
    def test_roundtrip(self, signer):
        token = signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service", "mlflow:read"],
        )
        claims = signer.verify(token)
        assert claims["sub"] == "service:roots-mlops-training"
        assert claims["warden:workspace_id"] == "system"
        assert claims["warden:scopes"] == ["service", "mlflow:read"]
        assert claims["iss"] == "warden"
        assert claims["aud"] == "fangorn-platform"

    def test_expired_token_rejected(self):
        signer = TokenSigner()
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
            ttl_seconds=-1,
        )
        with pytest.raises(jwt.ExpiredSignatureError):
            signer.verify(token)

    def test_wrong_key_rejected(self):
        signer_a = TokenSigner()
        signer_b = TokenSigner()
        token = signer_a.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
        )
        with pytest.raises(jwt.InvalidSignatureError):
            signer_b.verify(token)

    def test_ephemeral_key_generation(self):
        signer = TokenSigner()
        assert signer.public_pem.startswith("-----BEGIN PUBLIC KEY-----")

    def test_pem_key_loading(self, pem_key):
        signer = TokenSigner(private_key_pem=pem_key)
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
        )
        claims = signer.verify(token)
        assert claims["sub"] == "svc"

    def test_custom_claims(self, signer):
        token = signer.sign(
            subject="service:entmoot",
            workspace_id="system",
            scopes=["agent:execute"],
            delegate_id="entmoot-worker",
            execution_id="sched-abc",
        )
        claims = signer.verify(token)
        assert claims["warden:delegate_id"] == "entmoot-worker"
        assert claims["warden:execution_id"] == "sched-abc"

    def test_scopes_in_token(self, signer):
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service", "mlflow:read", "mlflow:write", "pipeline:submit"],
        )
        claims = signer.verify(token)
        assert claims["warden:scopes"] == [
            "service",
            "mlflow:read",
            "mlflow:write",
            "pipeline:submit",
        ]

    def test_ttl_respected(self, signer):
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
            ttl_seconds=3600,
        )
        claims = signer.verify(token)
        assert claims["exp"] - claims["iat"] == 3600

    def test_optional_claims_absent_when_not_set(self, signer):
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
        )
        claims = signer.verify(token)
        assert "warden:delegate_id" not in claims
        assert "warden:execution_id" not in claims
        assert "warden:readable_workspace_ids" not in claims
        # The retired delegation-grant claim is never issued.
        assert not any("grant" in key for key in claims)

    def test_aud_claim_present(self, signer):
        """Signed tokens include the fangorn-platform audience claim."""
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
        )
        claims = signer.verify(token)
        assert claims["aud"] == "fangorn-platform"

    def test_token_without_aud_rejected(self):
        """Tokens missing the audience claim are rejected by verify()."""
        signer = TokenSigner()
        # Manually craft a token without aud
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        claims = {
            "sub": "svc",
            "iss": "warden",
            "iat": int(now.timestamp()),
            "exp": int(now.timestamp()) + 3600,
            "warden:workspace_id": "ws-1",
            "warden:scopes": ["service"],
        }
        token = jwt.encode(claims, signer._private_key, algorithm="ES256")
        with pytest.raises(jwt.InvalidTokenError):
            signer.verify(token)

    def test_default_ttl_is_3600(self, signer):
        """Default TTL is 3600 seconds (1 hour)."""
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
        )
        claims = signer.verify(token)
        assert claims["exp"] - claims["iat"] == 3600


class TestRequireSigningKey:
    """Tests for require_signing_key enforcement."""

    def test_require_signing_key_without_pem_raises(self):
        """require_signing_key=True with no PEM raises ValueError."""
        with pytest.raises(ValueError, match="WARDEN_SIGNING_KEY_PEM is required"):
            TokenSigner(require_signing_key=True)

    def test_require_signing_key_with_pem_succeeds(self, pem_key):
        """require_signing_key=True with a valid PEM works normally."""
        signer = TokenSigner(private_key_pem=pem_key, require_signing_key=True)
        token = signer.sign(subject="svc", workspace_id="ws-1", scopes=["service"])
        claims = signer.verify(token)
        assert claims["sub"] == "svc"

    def test_ephemeral_key_allowed_by_default(self):
        """require_signing_key=False (default) allows ephemeral key."""
        signer = TokenSigner()
        assert signer.public_pem.startswith("-----BEGIN PUBLIC KEY-----")

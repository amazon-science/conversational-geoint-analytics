"""Tests for KMS OAuth-token encryption.

Covers the encrypt/decrypt round-trip (KMS client mocked) and the
``get_token_encryption()`` selection logic — in particular the fail-closed
``WARDEN_REQUIRE_TOKEN_ENCRYPTION`` path that deployed environments rely on so
a missing key aborts startup instead of silently storing plaintext tokens.
"""

import base64
from unittest.mock import MagicMock, patch

import pytest

from fangorn.warden.infrastructure import encryption
from fangorn.warden.infrastructure.encryption import (
    TokenEncryption,
    _region_from_arn,
    get_token_encryption,
)

_KEY_ARN = "arn:aws:kms:us-west-1:123456789012:key/abc-123"


@pytest.fixture(autouse=True)
def _reset_singleton_and_env(monkeypatch):
    """Isolate the module-global singleton and the two env vars per test."""
    monkeypatch.delenv("WARDEN_TOKEN_ENCRYPTION_KEY_ARN", raising=False)
    monkeypatch.delenv("WARDEN_REQUIRE_TOKEN_ENCRYPTION", raising=False)
    encryption._instance = None
    yield
    encryption._instance = None


def _fake_kms() -> MagicMock:
    """A KMS client whose decrypt inverts encrypt for a known blob."""
    client = MagicMock()
    client.encrypt.return_value = {"CiphertextBlob": b"cipher-bytes"}
    client.decrypt.return_value = {"Plaintext": b"secret-token"}
    return client


class TestRegionFromArn:
    def test_full_arn_yields_region(self):
        assert _region_from_arn(_KEY_ARN) == "us-west-1"

    def test_bare_key_id_yields_none(self):
        assert _region_from_arn("abc-123") is None

    def test_alias_name_yields_none(self):
        assert _region_from_arn("alias/fangorn-token") is None


class TestClientRegion:
    def test_kms_client_uses_key_arn_region_over_ambient(self, monkeypatch):
        # Ambient region differs from the key's — the client must follow the ARN,
        # else KMS rejects it with "Invalid arn <region>" (the integ failure).
        monkeypatch.setenv("AWS_REGION", "us-west-2")
        with patch.object(encryption.boto3, "client") as mock_client:
            TokenEncryption(_KEY_ARN)
        assert mock_client.call_args.kwargs["region_name"] == "us-west-1"

    def test_explicit_region_wins(self):
        with patch.object(encryption.boto3, "client") as mock_client:
            TokenEncryption(_KEY_ARN, region="eu-central-1")
        assert mock_client.call_args.kwargs["region_name"] == "eu-central-1"

    def test_unresolvable_region_fails_loud(self, monkeypatch):
        # A bare key id carries no region; with no explicit override there is no
        # ambient fallback — a region that would not match the key is worse than
        # a clear error, so construction fails rather than guessing AWS_REGION.
        monkeypatch.setenv("AWS_REGION", "us-west-2")
        with pytest.raises(ValueError, match="Cannot resolve the KMS region"):
            TokenEncryption("abc-123")


class TestTokenEncryption:
    def test_encrypt_returns_base64_ciphertext(self):
        with patch.object(encryption.boto3, "client", return_value=_fake_kms()):
            enc = TokenEncryption("arn:aws:kms:us-east-1:1:key/abc")
            out = enc.encrypt("secret-token")
        assert out == base64.b64encode(b"cipher-bytes").decode("utf-8")

    def test_decrypt_inverts_encrypt(self):
        kms = _fake_kms()
        with patch.object(encryption.boto3, "client", return_value=kms):
            enc = TokenEncryption("arn:aws:kms:us-east-1:1:key/abc")
            plaintext = enc.decrypt(base64.b64encode(b"cipher-bytes").decode("utf-8"))
        assert plaintext == "secret-token"

    def test_empty_string_passes_through_unencrypted(self):
        with patch.object(encryption.boto3, "client", return_value=_fake_kms()):
            enc = TokenEncryption("arn:aws:kms:us-east-1:1:key/abc")
            assert enc.encrypt("") == ""
            assert enc.decrypt("") == ""

    def test_decrypt_returns_none_on_kms_failure(self):
        kms = _fake_kms()
        kms.decrypt.side_effect = RuntimeError("key rotated")
        with patch.object(encryption.boto3, "client", return_value=kms):
            enc = TokenEncryption("arn:aws:kms:us-east-1:1:key/abc")
            assert enc.decrypt("Y2lwaGVy") is None


class TestGetTokenEncryption:
    def test_returns_instance_when_key_configured(self, monkeypatch):
        monkeypatch.setenv(
            "WARDEN_TOKEN_ENCRYPTION_KEY_ARN", "arn:aws:kms:us-east-1:1:key/abc"
        )
        with patch.object(encryption.boto3, "client", return_value=_fake_kms()):
            enc = get_token_encryption()
        assert isinstance(enc, TokenEncryption)

    def test_plaintext_fallback_when_key_absent_and_not_required(self):
        # Local-dev default: no key, no require flag -> None (plaintext), no raise.
        assert get_token_encryption() is None

    def test_fails_closed_when_required_but_key_absent(self, monkeypatch):
        monkeypatch.setenv("WARDEN_REQUIRE_TOKEN_ENCRYPTION", "true")
        with pytest.raises(RuntimeError, match="WARDEN_TOKEN_ENCRYPTION_KEY_ARN"):
            get_token_encryption()

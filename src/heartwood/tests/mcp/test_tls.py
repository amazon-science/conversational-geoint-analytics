"""verify_tls_material — startup validation of mounted TLS files.

Cert material is generated at test time with ``openssl`` into a temp dir, never
committed — real key bytes should never live in git. Skips where ``openssl`` is
unavailable.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from fangorn.heartwood.mcp import verify_tls_material
from fangorn.heartwood.mcp.models import MCPServerSettings

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="openssl not on PATH"
)


@pytest.fixture(scope="module")
def certs(tmp_path_factory) -> dict[str, str]:
    """A valid self-signed cert+key, a non-matching key, plus empty/malformed."""
    d = tmp_path_factory.mktemp("tls")
    cert, key = d / "cert.pem", d / "key.pem"
    mismatch, empty, malformed = d / "mismatch.pem", d / "empty.pem", d / "bad.pem"
    subprocess.run(  # nosec B607
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "3650",
            "-nodes",
            "-subj",
            "/CN=fangorn-test-npe",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(  # nosec B607
        ["openssl", "genrsa", "-out", str(mismatch), "2048"],
        check=True,
        capture_output=True,
    )
    empty.write_text("")
    malformed.write_text("not a pem at all\n")
    return {
        "cert": str(cert),
        "key": str(key),
        "mismatch": str(mismatch),
        "empty": str(empty),
        "malformed": str(malformed),
        "missing": str(d / "does_not_exist.pem"),
    }


class TestClientCert:
    def test_valid_pair_passes(self, certs):
        verify_tls_material(
            client_cert_path=certs["cert"], client_key_path=certs["key"]
        )

    def test_mismatched_key_raises(self, certs):
        with pytest.raises(ValueError, match="does not match|malformed|mismatch"):
            verify_tls_material(
                client_cert_path=certs["cert"], client_key_path=certs["mismatch"]
            )

    def test_empty_cert_raises(self, certs):
        with pytest.raises(ValueError, match="empty|malformed|truncated"):
            verify_tls_material(
                client_cert_path=certs["empty"], client_key_path=certs["key"]
            )

    def test_malformed_cert_raises(self, certs):
        with pytest.raises(ValueError, match="malformed|empty|truncated"):
            verify_tls_material(
                client_cert_path=certs["malformed"], client_key_path=certs["key"]
            )

    def test_missing_file_raises_not_found(self, certs):
        with pytest.raises(ValueError, match="not found"):
            verify_tls_material(
                client_cert_path=certs["missing"], client_key_path=certs["key"]
            )

    def test_cert_without_key_raises(self, certs):
        # The config layer enforces both-or-neither; defend the boundary anyway.
        with pytest.raises(ValueError, match="client key path is empty"):
            verify_tls_material(client_cert_path=certs["cert"], client_key_path=None)

    def test_error_never_leaks_key_bytes(self, certs):
        key_bytes = Path(certs["mismatch"]).read_text()
        with pytest.raises(ValueError) as exc:
            verify_tls_material(
                client_cert_path=certs["cert"], client_key_path=certs["mismatch"]
            )
        assert key_bytes not in str(exc.value)


class TestCaBundle:
    def test_valid_ca_passes(self, certs):
        # A self-signed cert is a fine CA PEM for load_verify_locations.
        verify_tls_material(ca_bundle_path=certs["cert"])

    def test_empty_ca_raises(self, certs):
        with pytest.raises(ValueError, match="empty|truncated|not valid PEM"):
            verify_tls_material(ca_bundle_path=certs["empty"])

    def test_malformed_ca_raises(self, certs):
        with pytest.raises(ValueError, match="not valid PEM|empty|truncated"):
            verify_tls_material(ca_bundle_path=certs["malformed"])

    def test_missing_ca_raises_not_found(self, certs):
        with pytest.raises(ValueError, match="not found"):
            verify_tls_material(ca_bundle_path=certs["missing"])


class TestNoMaterial:
    def test_all_none_is_noop(self):
        # A connector with no mTLS and no CA bundle validates nothing.
        verify_tls_material()


class TestMtlsCertAccessor:
    """MCPServerSettings.mtls_cert validates the material and returns the pair —
    the single verb each connector lifespan calls instead of copying the block."""

    @pytest.fixture(autouse=True)
    def _no_ambient_ca(self, monkeypatch):
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
        monkeypatch.delenv("CA_BUNDLE_PATH", raising=False)

    def test_returns_none_when_unset(self):
        assert MCPServerSettings().mtls_cert() is None

    def test_returns_pair_and_validates(self, certs):
        cfg = MCPServerSettings(
            client_cert_path=certs["cert"], client_key_path=certs["key"]
        )
        assert cfg.mtls_cert() == (certs["cert"], certs["key"])

    def test_raises_on_mismatched_key(self, certs):
        cfg = MCPServerSettings(
            client_cert_path=certs["cert"], client_key_path=certs["mismatch"]
        )
        with pytest.raises(ValueError, match="does not match|malformed|mismatch"):
            cfg.mtls_cert()

    def test_ca_bundle_read_from_ssl_cert_file(self, certs, monkeypatch):
        monkeypatch.setenv("SSL_CERT_FILE", certs["cert"])
        cfg = MCPServerSettings()
        assert cfg.ca_bundle_path == certs["cert"]
        # Valid CA PEM validates; no client cert → returns None.
        assert cfg.mtls_cert() is None

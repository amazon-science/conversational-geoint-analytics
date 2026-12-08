"""Startup validation of mounted TLS material.

A connector's mTLS client cert (an NPE cert) and the platform CA bundle arrive
as files mounted from Kubernetes secrets. A secret that is missing, empty,
truncated, or holds a mismatched cert/key pair otherwise fails only later, per
request, with an opaque handshake error — the failure looks intermittent and is
hard to attribute (a "randomly broken" connector).

``verify_tls_material`` loads whatever is provided into an ``ssl.SSLContext`` at
startup — the same operation the HTTP client performs — so a broken mount
becomes an immediate, legible failure: the server refuses to start and the pod
never becomes Ready, instead of running and failing calls silently. It uses only
the standard library (no ``cryptography`` dependency) and never logs or includes
key material in its errors.
"""

from __future__ import annotations

import ssl
from pathlib import Path


def _require_file(path: str | None, what: str) -> None:
    if not path:
        raise ValueError(f"TLS {what} path is empty")
    if not Path(path).is_file():
        raise ValueError(f"TLS {what} file not found at {path}")


def verify_tls_material(
    *,
    client_cert_path: str | None = None,
    client_key_path: str | None = None,
    ca_bundle_path: str | None = None,
) -> None:
    """Fail loud if mounted TLS files are missing, empty, malformed, or mismatched.

    Loads the given files into an ``ssl.SSLContext`` exactly as an ``httpx``
    client would, so a broken mount is caught at startup rather than per request.
    Any argument left ``None``/empty is skipped, so a connector with no mTLS and
    no CA bundle validates nothing.

    Args:
        client_cert_path: Path to the mounted client certificate (PEM), or None.
        client_key_path: Path to the matching private key (PEM), or None. Must be
            set together with ``client_cert_path`` (the config layer enforces
            both-or-neither).
        ca_bundle_path: Path to the CA bundle the client trusts (typically
            ``SSL_CERT_FILE``), or None.

    Raises:
        ValueError: If a provided file is absent, empty, not valid PEM, or — for
            the cert/key pair — the key does not match the certificate. The
            message names the offending path but never includes key material.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    if ca_bundle_path:
        _require_file(ca_bundle_path, "CA bundle")
        try:
            ctx.load_verify_locations(cafile=ca_bundle_path)
        except (ssl.SSLError, OSError) as exc:
            raise ValueError(
                f"CA bundle at {ca_bundle_path} is empty, truncated, or not valid "
                f"PEM: {exc}"
            ) from exc

    if client_cert_path or client_key_path:
        _require_file(client_cert_path, "client certificate")
        _require_file(client_key_path, "client key")
        try:
            ctx.load_cert_chain(certfile=client_cert_path, keyfile=client_key_path)
        except (ssl.SSLError, OSError) as exc:
            raise ValueError(
                f"client certificate/key (cert={client_cert_path}, "
                f"key={client_key_path}) is empty, truncated, malformed, or the "
                f"key does not match the certificate: {exc}"
            ) from exc

"""The OpenAPI lifespan validates mTLS material BEFORE the first outbound call
and passes the same cert to the spec fetch.

Pins three reversions that otherwise keep the suite green: moving or removing the
verify block, reverting the client's cert to the un-validated ``client_cert()``,
and dropping ``cert`` from ``load_spec`` (the first outbound request going out
with no client cert against an NPE-protected host).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "tic_tac_toe.yaml"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # OpenAPIConfig is instantiated at module import, so the vars must exist
    # before `fangorn.roots.connectors.openapi.app` loads (same pattern as test_dynamic_registration).
    monkeypatch.setenv("ROOTS_OPENAPI_WARDEN_URL", "http://warden:8010")
    monkeypatch.setenv("ROOTS_OPENAPI_SPEC_URL", f"file://{FIXTURE}")
    monkeypatch.setenv("ROOTS_OPENAPI_SERVER_NAME", "roots-openapi-test")


@pytest.fixture
def openapi_app():
    import sys

    for mod in list(sys.modules):
        if mod.startswith("fangorn.roots.connectors.openapi"):
            sys.modules.pop(mod, None)
    from fangorn.roots.connectors.openapi import app as app_module

    return app_module


def _stub_downstream(app_module, monkeypatch):
    """Neutralise everything after the spec fetch so the lifespan reaches yield."""
    monkeypatch.setattr(app_module, "shutdown_tracing", lambda: None)
    monkeypatch.setattr(app_module, "extract_operations", lambda *a, **k: [])
    monkeypatch.setattr(app_module, "create_auth_provider", lambda cfg: MagicMock())
    monkeypatch.setattr(app_module, "register_operations", lambda *a, **k: None)
    monkeypatch.setattr(
        app_module, "_resolve_base_url", lambda spec, cfg: "https://api.test"
    )
    client = MagicMock()
    client.close = AsyncMock()
    monkeypatch.setattr(app_module, "OpenAPIClient", lambda **k: client)


async def _run(app_module):
    app = MagicMock()
    app.config.server_name = "roots-openapi-test"
    async with app_module.lifespan(app):
        pass


class TestLifespanMtls:
    async def test_verify_runs_before_fetch_and_cert_reaches_load_spec(
        self, openapi_app, monkeypatch
    ):
        _stub_downstream(openapi_app, monkeypatch)
        order: list[str] = []
        cert = ("/c/tls.crt", "/c/tls.key")

        def fake_mtls_cert(self):
            order.append("verify")
            return cert

        monkeypatch.setattr(type(openapi_app.config), "mtls_cert", fake_mtls_cert)

        async def fake_load_spec(url, *, timeout, cert=None):
            order.append("load_spec")
            assert cert == ("/c/tls.crt", "/c/tls.key"), "cert not forwarded to fetch"
            return {"openapi": "3.0.0", "servers": [{"url": "https://api.test"}]}

        monkeypatch.setattr(openapi_app, "load_spec", fake_load_spec)
        await _run(openapi_app)
        assert order == ["verify", "load_spec"], "verify must run before the fetch"

    async def test_broken_cert_fails_loud_before_any_fetch(
        self, openapi_app, monkeypatch
    ):
        _stub_downstream(openapi_app, monkeypatch)
        fetched: list[bool] = []

        def _raise(self):
            raise ValueError("client cert and key do not match")

        monkeypatch.setattr(type(openapi_app.config), "mtls_cert", _raise)

        async def fake_load_spec(*a, **k):
            fetched.append(True)
            return {}

        monkeypatch.setattr(openapi_app, "load_spec", fake_load_spec)
        with pytest.raises(ValueError, match="do not match"):
            await _run(openapi_app)
        assert not fetched, "load_spec must not run when cert validation fails"

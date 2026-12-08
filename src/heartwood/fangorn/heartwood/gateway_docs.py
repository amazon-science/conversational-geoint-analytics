"""Serve FastAPI's interactive docs behind a gateway path prefix.

Envoy strips the ``/{service}`` prefix before a request reaches the app, so the
app's own routes stay unprefixed — but the browser still sees
``/{service}/openapi.json``. FastAPI's built-in docs emit the app-absolute
``/openapi.json``, which 404s through the gateway, and ``root_path`` is unusable
here because it re-prefixes the mounted MCP sub-apps' routes. So each service
constructs ``FastAPI(docs_url=None, redoc_url=None, servers=[{"url": prefix}])``
(the ``docs_url``/``redoc_url`` disable can only happen at construction) and then
calls :func:`register_gateway_docs` to register prefix-aware ``/docs`` and
``/redoc`` that point Swagger/ReDoc at the gateway-prefixed spec URL.

The docs paths stay in each service's ``AuthMiddleware`` ``exclude_paths`` and are
authenticated at the gateway by a Warden ext_authz SecurityPolicy (mirroring the
MLflow/Grafana routes) — not by the Bearer-only in-process middleware.
"""

from fastapi import FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse


def register_gateway_docs(app: FastAPI, prefix: str) -> None:
    """Register ``/docs`` and ``/redoc`` pointing at the gateway-prefixed spec.

    Args:
        app: The FastAPI app, constructed with ``docs_url=None, redoc_url=None``.
        prefix: The gateway path prefix Envoy strips (e.g. ``/xylem``), prepended
            to ``app.openapi_url`` so the browser fetches the spec through the
            gateway.
    """
    spec_url = f"{prefix}{app.openapi_url}"

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui_html() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url=spec_url, title=f"{app.title} - Swagger UI"
        )

    @app.get("/redoc", include_in_schema=False)
    async def redoc_html() -> HTMLResponse:
        return get_redoc_html(openapi_url=spec_url, title=f"{app.title} - ReDoc")

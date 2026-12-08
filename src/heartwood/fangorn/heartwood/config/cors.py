"""CORS configuration for Fangorn platform services.

This module provides shared CORS configuration to ensure consistent
security settings across all FastAPI services.

Environment Variables:
    FANGORN_CORS_ORIGINS: Comma-separated list of allowed origins.
        Defaults to localhost development origins.
    FANGORN_CORS_ALLOW_ALL: Set to "true" to allow all origins (dev only).
        Defaults to "false".
"""

import logging
import os

DEFAULT_ORIGINS = [
    "http://localhost:3000",  # Gateway / Next.js dev
    "http://localhost:5173",  # Vite dev
    "http://localhost:8080",  # Keycloak
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
]

PRODUCTION_ORIGINS = [
    "https://fangorn.internal",
]


def get_cors_origins() -> list[str]:
    """Get allowed CORS origins from environment or defaults.

    Returns:
        List of allowed origin URLs.

    Environment Variables:
        FANGORN_CORS_ORIGINS: Comma-separated list of origins.
        FANGORN_CORS_ALLOW_ALL: Set to "true" for wildcard (dev only).
    """
    allow_all = os.getenv("FANGORN_CORS_ALLOW_ALL", "false").lower() == "true"
    if allow_all:
        fangorn_env = os.getenv("FANGORN_ENV", "development").lower()
        if fangorn_env == "production":
            logging.getLogger(__name__).error(
                "SECURITY: FANGORN_CORS_ALLOW_ALL=true in production — refusing wildcard CORS. "
                "Remove this setting or set FANGORN_ENV to a non-production value."
            )
        else:
            return ["*"]

    origins_env = os.getenv("FANGORN_CORS_ORIGINS")
    if origins_env:
        return [o.strip() for o in origins_env.split(",") if o.strip()]

    return DEFAULT_ORIGINS


CORS_ALLOWED_HEADERS = [
    "Authorization",
    "Content-Type",
    "X-Fangorn-Workspace",
    "X-Fangorn-Execution",
    # OTEL trace context headers
    "traceparent",
    "tracestate",
    "baggage",
]

CORS_ALLOWED_METHODS = ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"]


__all__ = [
    "get_cors_origins",
    "CORS_ALLOWED_HEADERS",
    "CORS_ALLOWED_METHODS",
    "DEFAULT_ORIGINS",
    "PRODUCTION_ORIGINS",
]

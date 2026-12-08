"""Configuration modules for Fangorn core.

Provides environment-variable-based configuration via pydantic-settings.
"""

from .base import BaseLoadableSettings
from .cors import (
    CORS_ALLOWED_HEADERS,
    CORS_ALLOWED_METHODS,
    DEFAULT_ORIGINS,
    PRODUCTION_ORIGINS,
    get_cors_origins,
)
from .timeouts import TIMEOUTS, TimeoutTiers

__all__ = [
    "BaseLoadableSettings",
    "CORS_ALLOWED_HEADERS",
    "CORS_ALLOWED_METHODS",
    "DEFAULT_ORIGINS",
    "PRODUCTION_ORIGINS",
    "TIMEOUTS",
    "TimeoutTiers",
    "get_cors_origins",
]

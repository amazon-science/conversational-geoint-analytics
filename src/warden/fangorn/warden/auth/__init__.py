"""Authentication module for Warden.

Provides JWT validation against Keycloak's JWKS endpoint.
"""

from fangorn.warden.auth.exceptions import JWTExpiredError, JWTValidationError
from fangorn.warden.auth.jwt_validator import JWTClaims, JWTValidator

__all__ = [
    "JWTClaims",
    "JWTExpiredError",
    "JWTValidationError",
    "JWTValidator",
]

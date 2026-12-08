"""JWT validation for Warden using PyJWT.

Validates JWTs against JWKS endpoints (Keycloak or Cognito) using RS256 algorithm.

IMPORTANT: PyJWKClient.fetch_data() uses synchronous urllib.request.urlopen.
All validation calls must be dispatched to a thread executor (asyncio.to_thread)
to avoid blocking the async event loop. The validate_async() method handles this.
"""

import asyncio

from jwt import (
    ExpiredSignatureError,
    InvalidTokenError,
    PyJWKClient,
    PyJWKClientConnectionError,
    decode,
)
from pydantic import BaseModel, Field

from fangorn.heartwood import PlatformRole
from fangorn.warden.auth.exceptions import (
    JWKSFetchError,
    JWTExpiredError,
    JWTValidationError,
)
from fangorn.warden.auth.permissions import normalize_role_name, resolve_platform_role
from fangorn.warden.auth.role_mapper import (
    RoleMappingConfig,
    gather_platform_claim_values,
)


def _dedupe_normalized(values: list) -> list[str]:
    """Normalize and de-duplicate candidate role names, preserving order."""
    seen: dict[str, None] = {}
    for value in values:
        seen.setdefault(normalize_role_name(value), None)
    return list(seen)


class JWTClaims(BaseModel):
    """Validated JWT claims.

    Contains the essential claims extracted from a validated JWT token.
    Works with both Keycloak and Cognito tokens.
    """

    sub: str = Field(description="Subject (user ID)")
    exp: int = Field(description="Expiration timestamp")
    iss: str = Field(description="Issuer URL")
    aud: str | list[str] | None = Field(default=None, description="Audience")
    # Cognito-specific claims
    token_use: str | None = Field(default=None, description="Token use (access/id)")
    client_id: str | None = Field(default=None, description="Cognito client ID")
    # Keycloak-specific claims
    azp: str | None = Field(default=None, description="Authorized party (Keycloak)")
    # Identity claims (Keycloak id_token / userinfo)
    email: str | None = Field(default=None, description="User email address")
    preferred_username: str | None = Field(
        default=None, description="Preferred username (Keycloak)"
    )
    # Platform roles (normalized from Keycloak realm_access.roles
    # or Cognito cognito:groups)
    platform_roles: list[str] = Field(
        default_factory=list,
        description="Platform roles (Keycloak realm roles or Cognito groups)",
    )
    # Every claim value that MAY name a platform role, gathered from the same
    # paths role_mapper uses to write users.role, so the gate and the UI's role
    # resolve from identical evidence. See fangorn.warden.auth.role_mapper.
    platform_claim_values: list[str] = Field(
        default_factory=list,
        description=(
            "Normalized candidate platform-role names from every claim path "
            "the role mapper reads. The evidence resolve_platform_role compares."
        ),
    )
    # Scopes carried by Warden-signed execution tokens (warden:scopes claim).
    # Empty for raw identity JWTs (Keycloak/Cognito), which are not scoped.
    scopes: list[str] = Field(
        default_factory=list,
        description="Scopes from a Warden execution token (e.g. 'service')",
    )
    # True when these claims came from a live-browser (interactive, non-delegated)
    # execution token, whose realm roles are gone — the marker that its platform
    # role must be re-resolved from users.role rather than read off the token.
    # False for identity JWTs and for delegated/service execution tokens, which
    # resolve their authority from the token itself (or hold none).
    interactive_platform_eligible: bool = Field(
        default=False,
        description=(
            "Interactive execution token eligible for platform-role "
            "re-resolution from users.role (see fangorn.warden.auth.role_mapper)."
        ),
    )

    @property
    def platform_role_candidates(self) -> list[str]:
        """Every claim value that may name a platform role, normalized.

        ``platform_claim_values`` wins outright when present rather than being
        unioned with ``platform_roles``: the gatherer that produced it already
        applied the provider's precedence rules, and re-adding the raw roles
        would undo them — a Cognito ``custom:role`` set to a non-admin value is
        meant to shadow an admin *group*, not lose to it.

        ``platform_roles`` is the fallback for a claim set the gatherer saw
        nothing in: a directly-constructed ``JWTClaims``, or a machine identity
        whose only evidence is its scope claim. Reading just one field would
        either drop that evidence or break the precedence.

        This is the input :func:`~fangorn.warden.auth.permissions.resolve_platform_role`
        expects; call it rather than picking a field.
        """
        if self.platform_claim_values:
            return _dedupe_normalized(self.platform_claim_values)
        return _dedupe_normalized(self.platform_roles)


def is_service_principal(claims: JWTClaims, system_subject_prefixes: list[str]) -> bool:
    """Return True if the token's principal is a machine/service account.

    A Keycloak service account presents ``preferred_username``/``azp`` shaped
    like ``service-account-<client>`` (matched against ``system_subject_prefixes``);
    a Cognito ``client_credentials`` token carries a ``client_id``, no
    ``email``, and the client itself as ``sub``. A Cognito user's own access
    token also has a ``client_id`` and no ``email``, but its ``sub`` is the
    user, so it is not a service principal.

    Shared by ``/token/exchange`` and the identity-store routes so the
    definition of "service principal" cannot drift between them. It admits every
    machine identity; ``require_service_principal`` additionally requires the
    UI's own client by name.
    """
    principal_name = claims.preferred_username or claims.azp or claims.sub
    if any(principal_name.startswith(p) for p in system_subject_prefixes):
        return True
    return bool(
        claims.client_id and not claims.email and claims.sub == claims.client_id
    )


class JWTValidator:
    """Validates JWTs against JWKS endpoint using PyJWT.

    This validator fetches public keys from the JWKS endpoint and uses them
    to verify JWT signatures. Keys are cached automatically by PyJWKClient.

    Works with both Keycloak and Cognito identity providers.
    """

    def __init__(
        self,
        jwks_url: str,
        audience: str | None = None,
        issuer: str | None = None,
        scope_resource_server: str | None = None,
        platform_claim_mapping: RoleMappingConfig | None = None,
    ):
        """Initialize validator.

        Args:
            jwks_url: JWKS endpoint URL
                - Keycloak: https://keycloak/realms/fangorn/protocol/openid-connect/certs
                - Cognito: https://cognito-idp.{region}.amazonaws.com/{pool_id}/.well-known/jwks.json
            audience: Expected audience claim (optional)
                - Keycloak: typically the client ID
                - Cognito: the app client ID (for access tokens, use client_id claim instead)
            issuer: Expected issuer claim (optional)
                - Keycloak: https://keycloak/realms/fangorn
                - Cognito: https://cognito-idp.{region}.amazonaws.com/{pool_id}
            scope_resource_server: Cognito resource-server identifier whose
                OAuth scopes may name a platform role (see
                :meth:`_platform_roles_from_scope`). Left unset, no scope
                confers a platform role.
            platform_claim_mapping: The provider's role mapping, supplied by
                the role mapper so the gate and ``users.role`` gather evidence by
                the same paths AND the same precedence. Left unset, claim
                evidence does not confer platform authority.
        """
        self._jwks_client = PyJWKClient(jwks_url, cache_keys=True)
        self._audience = audience
        self._issuer = issuer
        self._scope_resource_server = scope_resource_server
        self._platform_claim_mapping = platform_claim_mapping

    def resolve_platform_role(self, claims: JWTClaims) -> PlatformRole:
        """Resolve platform authority using this validator's provider mapping.

        The mapping supplied at startup contains both the provider's claim
        precedence and its effective admin-group override. Keeping the final
        comparison here prevents ``/authorize`` from gathering evidence with a
        provider override and then comparing it against the unrelated global
        fallback.

        Args:
            claims: Verified and normalized identity claims.

        Returns:
            The resolved platform role, or ``none`` when no provider mapping is
            configured.
        """
        if self._platform_claim_mapping is None:
            return PlatformRole.NONE
        return resolve_platform_role(
            claims.platform_role_candidates,
            self._platform_claim_mapping.admin_groups,
        )

    def _platform_roles_from_scope(self, scope_str: object) -> list[str]:
        """Read platform roles out of a Cognito ``client_credentials`` scope claim.

        A scope and a platform role are different things: a scope says what a
        token may do against *one* resource server, a platform role says who the
        principal is platform-wide. Cognito keeps scopes apart by resource-server
        identifier — ``fangorn-api/admin`` and ``other-app/admin`` are unrelated
        grants — so only the configured identifier's scopes may name a role. The
        suffix alone is not evidence of anything; a pool routinely hosts one
        resource server per application, and honouring a bare ``admin`` would let
        a grant on someone else's API satisfy ``is_platform_admin``.

        Args:
            scope_str: Raw ``scope`` claim (space-separated) or any other value.

        Returns:
            Role names from scopes belonging to ``scope_resource_server``, in
            claim order. Empty when no resource server is configured, so the
            narrow reading is the default.
        """
        if not self._scope_resource_server or not isinstance(scope_str, str):
            return []
        prefix = f"{self._scope_resource_server}/"
        return [
            scope.removeprefix(prefix)
            for scope in scope_str.split()
            if scope.startswith(prefix) and scope != prefix
        ]

    def warm_cache(self) -> None:
        """Pre-fetch JWKS keys to warm the cache.

        Call this during startup (in a thread). Subsequent cache refreshes
        (every ~300s) are handled by validate_async() which dispatches to
        a thread executor.
        """
        self._jwks_client.get_jwk_set()

    async def validate_async(self, token: str) -> JWTClaims:
        """Validate JWT in a thread executor to avoid blocking the event loop.

        PyJWKClient uses synchronous urllib internally. When the JWKS cache
        expires (every 300s), the next call blocks on an HTTP fetch. Running
        in a thread prevents this from stalling all concurrent requests.
        """
        return await asyncio.to_thread(self.validate, token)

    def _verified_payload(
        self, token: str, *, audience: str | None, verify_aud: bool
    ) -> dict:
        """Verify signature, issuer and expiry against JWKS; return raw claims.

        Shared by :meth:`validate` (which then normalizes into ``JWTClaims``)
        and :meth:`verify_raw` (which returns the raw claims), so the
        signature/issuer/expiry checks — and the mapping of PyJWT errors onto
        Warden's exception hierarchy — cannot drift between the two callers.
        Audience is enforced only when ``verify_aud`` is True.

        Raises:
            JWTValidationError: If token is invalid, expired, or signature fails
            JWKSFetchError: If the JWKS endpoint is unreachable
        """
        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(token)
            options = {"require": ["sub", "exp", "iss"]}
            if not verify_aud:
                options["verify_aud"] = False
            return decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=audience,
                issuer=self._issuer,
                options=options,
            )
        except ExpiredSignatureError:
            raise JWTExpiredError("Token expired") from None
        except PyJWKClientConnectionError as e:
            raise JWKSFetchError(f"JWKS endpoint unreachable: {e}") from e
        except InvalidTokenError as e:
            raise JWTValidationError(f"Invalid token: {e}")
        except Exception as e:
            raise JWTValidationError(f"Invalid token: {e}")

    def validate(self, token: str) -> JWTClaims:
        """Validate JWT and extract claims.

        Args:
            token: Raw JWT string (without Bearer prefix)

        Returns:
            JWTClaims with validated subject, expiration, issuer

        Raises:
            JWTValidationError: If token is invalid, expired, or signature fails
        """
        # Cognito access tokens don't have an 'aud' claim, they use 'client_id'
        # So we only verify audience if explicitly configured.
        payload = self._verified_payload(
            token,
            audience=self._audience if self._audience else None,
            verify_aud=bool(self._audience),
        )
        # Gather every claim value that MAY name a platform role BEFORE the
        # provider-specific pops below rearrange the payload. These paths come
        # from the role mapper, so the /authorize gate compares exactly the
        # evidence users.role was written from — the divergence that let a
        # Keycloak group render an admin UI whose every call 403'd.
        claim_candidates = gather_platform_claim_values(
            self._platform_claim_mapping, payload
        )

        # Extract platform roles from provider-specific claims
        # Keycloak: nested under realm_access.roles
        realm_access = payload.pop("realm_access", None)
        if isinstance(realm_access, dict):
            payload["platform_roles"] = realm_access.get("roles", [])

        # Cognito: flat list under cognito:groups
        cognito_groups = payload.pop("cognito:groups", None)
        if isinstance(cognito_groups, list) and not payload.get("platform_roles"):
            payload["platform_roles"] = cognito_groups

        # Cognito client_credentials: a machine identity has no groups, so the
        # scope claim is the only place its platform role can come from. Scoped
        # to one resource server — see _platform_roles_from_scope.
        scope_roles = self._platform_roles_from_scope(payload.get("scope", ""))
        if not payload.get("platform_roles") and scope_roles:
            payload["platform_roles"] = scope_roles

        # Recorded as gathered — NOT unioned with platform_roles, which would
        # undo the provider precedence the gatherer just applied. A claim set the
        # gatherer saw nothing in (a machine identity, whose only evidence is its
        # scope claim) falls back to platform_roles via
        # JWTClaims.platform_role_candidates.
        payload["platform_claim_values"] = claim_candidates

        return JWTClaims(**payload)

    def verify_raw(self, token: str) -> dict:
        """Verify a token against the provider JWKS and return its raw claims.

        Like :meth:`validate`, this proves the token was minted by the
        configured identity provider (signature + issuer + expiry). Unlike
        :meth:`validate`, it returns the full decoded payload — nested
        ``realm_access``, ``groups``, ``resource_access``, custom attributes —
        which role resolution reads via provider-specific claim paths, rather
        than the normalized ``JWTClaims``.

        Audience is intentionally NOT verified: an OAuth ``id_token`` is minted
        for the browser login client, not Warden's own audience, so enforcing
        Warden's audience here would reject legitimate id_tokens. Signature and
        issuer are the authenticity guarantee.

        Raises:
            JWTValidationError: If token is invalid, expired, or signature fails
            JWKSFetchError: If the JWKS endpoint is unreachable
        """
        return self._verified_payload(token, audience=None, verify_aud=False)

    async def verify_raw_async(self, token: str) -> dict:
        """Async wrapper for :meth:`verify_raw` (JWKS fetch is blocking urllib)."""
        return await asyncio.to_thread(self.verify_raw, token)

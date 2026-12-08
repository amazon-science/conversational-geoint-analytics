"""Platform-role resolution from verified identity-provider claims.

**One decision, made once, read twice.** ``users.role`` — what the UI reads to
decide whether to render the platform-admin surface — and the gate behind every
button on that surface both resolve through this module, over the same claim
paths, with the same normalization, against the same configured role names.

Two evaluators is how you get an admin UI in which every operation 403s: a
mapper that honoured a ``/admin`` group or an ``Admin`` case variant while
``/authorize`` compared exact strings against a narrower claim set would write
``users.role=admin`` for a user the gate then refuses. The paths below are
therefore the single definition of "which claims may name a platform role", and
:func:`fangorn.warden.auth.permissions.resolve_platform_role` is the single comparison.

Nothing provider-internal belongs in these paths. Keycloak grants every user in
a realm ``manage-account`` on its built-in ``account`` client via the
``default-roles-<realm>`` composite, so ``resource_access.account.roles`` is
deliberately absent — treating it as a platform role makes the entire realm
admin.
"""

from typing import Protocol

from pydantic import BaseModel, Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.utils.context import PlatformRole
from fangorn.warden.auth.permissions import normalize_role_name, resolve_platform_role

# The stored value of ``users.role`` for a principal holding no platform role.
# ``users.role`` predates PlatformRole and is read by the UI, so it keeps its
# own two-value vocabulary; the mapping between the two lives here.
STORED_ROLE_USER = "user"
STORED_ROLE_ADMIN = "admin"


class RoleMappingConfig(BaseModel):
    """Per-provider role mapping configuration."""

    claim_paths: list[str] = Field(
        default_factory=list,
        description="Dot-separated paths into the token claims to check for roles/groups",
    )
    admin_groups: list[str] = Field(
        default_factory=list,
        description=(
            "Claim values that map to the admin role. Compared "
            "case-insensitively and ignoring a leading '/', so a Keycloak "
            "group path matches the plain role name"
        ),
    )
    exclusive_claim_path: str | None = Field(
        default=None,
        description=(
            "A claim path that, when present and non-empty, is the ONLY evidence "
            "considered — a direct per-user assignment overrides group "
            "membership rather than adding to it. Cognito's 'custom:role' works "
            "this way: setting it to a non-admin value demotes a user who is "
            "also in an admin group. Precedence lives here, in the gatherer both "
            "the UI role and the gate read, so the two cannot apply it "
            "differently."
        ),
    )


DEFAULT_ROLE_MAPPINGS: dict[str, RoleMappingConfig] = {
    "keycloak": RoleMappingConfig(
        claim_paths=[
            "groups",
            "realm_access.roles",
            "resource_access.fangorn-ui.roles",
        ],
        admin_groups=[STORED_ROLE_ADMIN],
    ),
    "cognito": RoleMappingConfig(
        claim_paths=[
            "cognito:groups",
            "custom:groups",
            "groups",
        ],
        admin_groups=[STORED_ROLE_ADMIN],
        # A direct assignment decides on its own. It can only *name* a platform
        # role, though; an arbitrary attribute value matches nothing and so
        # grants nothing.
        exclusive_claim_path="custom:role",
    ),
}


def _get_value_at_path(obj: dict, path: str):
    """Traverse a dot-separated path into a nested dict."""
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(key)
        if current is None:
            return None
    return current


def _values_at(claims: dict, path: str) -> list:
    """Claim values at ``path`` as a list, dropping absent and empty entries."""
    value = _get_value_at_path(claims, path)
    if value is None or value == "":
        return []
    values = value if isinstance(value, list) else [value]
    return [v for v in values if v != "" and v is not None]


def gather_platform_claim_values(
    mapping: RoleMappingConfig | None, claims: dict
) -> list[str]:
    """Collect every candidate platform-role name out of a verified claim set.

    Evidence gathering only — it makes no authorization decision. Returned
    values are normalized so a caller that stores them (``JWTClaims``) and a
    caller that compares them immediately cannot disagree about case or a
    Keycloak group path's leading slash.

    Honours :attr:`RoleMappingConfig.exclusive_claim_path`, so a direct per-user
    assignment shadows group membership. That precedence has to live here rather
    than in either caller: a flat union computed by one side and a precedence
    rule applied by the other is precisely how the UI role and the gate came
    apart.

    Args:
        mapping: The provider's role mapping, or None for an unmapped provider.
        claims: The verified token payload.

    Returns:
        Normalized candidate names, in claim-path order, de-duplicated. Empty for
        an unmapped provider — fail closed.
    """
    if mapping is None:
        return []

    if mapping.exclusive_claim_path:
        exclusive = _values_at(claims, mapping.exclusive_claim_path)
        if exclusive:
            return list(
                dict.fromkeys(normalize_role_name(v) for v in exclusive),
            )

    seen: dict[str, None] = {}
    for path in mapping.claim_paths:
        for val in _values_at(claims, path):
            seen.setdefault(normalize_role_name(val), None)
    return list(seen)


def platform_role_from_stored_role(stored: str | None) -> PlatformRole:
    """Map a persisted ``users.role`` value onto a :class:`PlatformRole`.

    Used when re-resolving platform authority for an interactive session, where
    the browser holds a Warden execution token rather than an identity token, so
    the realm claims are no longer in hand. ``users.role`` was itself written by
    :meth:`RoleMapper.resolve` from verified claims, so this is the same decision
    read back — not a second one.
    """
    if stored is not None and normalize_role_name(stored) == STORED_ROLE_ADMIN:
        return PlatformRole.ADMIN
    return PlatformRole.NONE


class PlatformRoleUnavailable(Exception):
    """The stored platform role could not be read.

    Means "we cannot tell", not "you are not an admin". Every caller must fail
    as unavailable — a 503 with a retry hint, or an
    :attr:`~fangorn.heartwood.exceptions.codes.ErrorCode.SERVICE_UNAVAILABLE` deny —
    never as a refusal.

    Answering "not an admin" while ``users.role`` is unreadable produced two
    different verdicts for one users-table blip: /ext-authz returned 503 at
    /grafana while /authorize allowed the session with
    :attr:`PlatformRole.NONE`, so every in-process admin route 403'd as though
    the role had been revoked. A refusal is also indistinguishable from a real
    one in the audit trail.
    """


class SupportsPlatformRole(Protocol):
    """The one method :func:`resolve_interactive_platform_role` needs.

    A structural type (not an import of the concrete store) so this auth module
    stays free of an infrastructure dependency and no import cycle can form.
    """

    async def get_platform_role(self, user_id: str) -> str | None: ...


def is_interactive_platform_eligible(payload: dict) -> bool:
    """Return whether an execution-token payload may carry platform authority.

    Only a live browser session is eligible: the ``/token/sessions`` exchange
    marks it ``warden:interactive`` and never attaches a delegate. Every other
    execution token — delegated, scheduled, service — is ineligible by
    construction, so unattended code cannot inherit its grantor's platform reach.

    This is the single definition of "eligible", shared by ``/authorize`` and the
    request-auth dependency so the two paths cannot drift on who may be an admin.
    """
    return (
        payload.get("warden:interactive") is True
        and payload.get("warden:delegate_id") is None
    )


async def resolve_interactive_platform_role(
    workspace_store: SupportsPlatformRole | None,
    subject: str,
    *,
    log_context: str = "",
) -> PlatformRole:
    """Re-resolve platform authority for an eligible interactive session.

    The browser holds a Warden execution token, not an identity token, so the
    realm claims are gone; the role is read from ``users.role`` — written by
    :class:`RoleMapper` from verified login claims — rather than stamped into the
    token. Reading it per request means revoking a user's admin role takes effect
    on their next call instead of when their token happens to expire.

    Either answers the stored decision or says it could not be read: an
    unreadable role raises :class:`PlatformRoleUnavailable` rather than
    resolving to :attr:`PlatformRole.NONE`. It used to swallow the failure, which
    made one blip mean 503 on the Envoy path and 403 on every in-process admin
    route — two policies for one unknown.

    A missing ``workspace_store`` raises the same way. It is a different cause
    (Warden came up without a database, rather than a read that failed) but the
    same fact: there is nothing to read the role from, so no caller may report a
    role. Deciding otherwise would put the "cannot tell means not an admin"
    conflation back for the one case where it is permanent rather than transient.

    Callers must gate on :func:`is_interactive_platform_eligible` first; this
    resolves the role for a subject already known to be eligible.

    Args:
        workspace_store: The store holding ``users.role``, or None when Warden
            has no store configured.
        subject: The principal whose stored role is read.
        log_context: Prefix for the warning logged when the role is unreadable,
            so the line can be tied back to the request that triggered it.

    Returns:
        The :class:`PlatformRole` the stored value maps to.

    Raises:
        PlatformRoleUnavailable: The stored role could not be read — no store is
            configured, or the read failed.
    """
    if workspace_store is None:
        logger.warning(
            f"{log_context}no workspace store, cannot read platform role for {subject}"
        )
        raise PlatformRoleUnavailable(
            f"no workspace store available to read the platform role for {subject}"
        )
    try:
        stored = await workspace_store.get_platform_role(subject)
    except Exception as e:
        logger.warning(f"{log_context}could not read platform role for {subject}: {e}")
        raise PlatformRoleUnavailable(
            f"could not read the platform role for {subject}: {e}"
        ) from e
    return platform_role_from_stored_role(stored)


class RoleMapper:
    """Resolves OAuth token claims to a platform role."""

    def __init__(self, mappings: dict[str, RoleMappingConfig] | None = None):
        self._mappings = mappings or DEFAULT_ROLE_MAPPINGS

    def mapping_for(self, provider: str) -> RoleMappingConfig | None:
        """The mapping this mapper applies for ``provider`` (None if unmapped).

        Handed to ``JWTValidator`` so the claim evidence it records on
        ``JWTClaims`` is gathered by the same rules — paths and precedence — that
        write ``users.role``.
        """
        return self._mappings.get(provider)

    def resolve_platform_role(self, provider: str, claims: dict) -> PlatformRole:
        """Determine the platform role from verified provider claims.

        Args:
            provider: The authentication provider name (keycloak, cognito).
            claims: The verified ID token payload.

        Returns:
            The resolved :class:`PlatformRole`. Unmapped providers resolve to
            :attr:`PlatformRole.NONE` — fail closed.
        """
        config = self._mappings.get(provider)
        if config is None:
            logger.debug(
                "role_mapper: no mapping for provider={}, resolving to none", provider
            )
            return PlatformRole.NONE

        values = gather_platform_claim_values(config, claims)
        role = resolve_platform_role(values, config.admin_groups)
        if role is PlatformRole.ADMIN:
            logger.info(
                "role_mapper: claims {} grant {} for provider={}",
                values,
                role,
                provider,
            )
        else:
            logger.debug(
                "role_mapper: no admin match for provider={} (candidates={})",
                provider,
                values,
            )
        return role

    def resolve(self, provider: str, claims: dict) -> str:
        """Resolve the value to persist in ``users.role``.

        Args:
            provider: The authentication provider name (keycloak, cognito).
            claims: The verified ID token payload.

        Returns:
            ``"admin"`` or ``"user"``.
        """
        role = self.resolve_platform_role(provider, claims)
        return STORED_ROLE_ADMIN if role is PlatformRole.ADMIN else STORED_ROLE_USER

"""Static role-action permission maps for authorization enforcement.

Maps workspace roles to the actions and scopes they are permitted.
Used by the authorize endpoint for role-action gating and by token
exchange for scope ceiling enforcement.

Three workspace roles:
- ``viewer``: read-only access to workspace data
- ``member``: can work in the workspace (read, write, execute)
- ``owner``: can manage workspace membership and settings

Platform administration (server registration, etc.) is handled
separately via identity-provider claims, not workspace membership — see
``resolve_platform_role`` below, which is the single comparison against the
active provider mapping.
"""

from collections.abc import Iterable

from pydantic import BaseModel, Field

from fangorn.heartwood.models.delegation import WRITE_OUTPUT_ACTION
from fangorn.heartwood.utils.context import PlatformRole

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"read", "resolve"},
    "member": {"read", "write", "execute", "resolve"},
    "owner": {"read", "write", "execute", "manage", "resolve"},
}

# Scopes mirror permissions today. Alias to single source of truth;
# split into a separate map only if scopes diverge from actions.
ROLE_SCOPES = ROLE_PERMISSIONS


class ActionRequirement(BaseModel):
    """What ``/authorize`` checks an action against."""

    permission: str = Field(
        description="The role permission and the resource grant the action needs"
    )
    scope: str = Field(description="The scope an unattended token must carry")


NAMED_ACTIONS: dict[str, ActionRequirement] = {
    WRITE_OUTPUT_ACTION: ActionRequirement(permission="write", scope="execute"),
}
"""Actions that are not themselves a permission and a scope.

Running code writing its own output needs the object's ``write`` grant, as any
change to it does, but only the ``execute`` scope, since producing output is
what running code does.
"""


def requirement_for(action: str) -> ActionRequirement:
    """What an action needs: as named in ``NAMED_ACTIONS``, else itself twice.

    Args:
        action: The action a caller asks ``/authorize`` for.

    Returns:
        The role permission and resource grant it needs, and the scope.
    """
    return NAMED_ACTIONS.get(action) or ActionRequirement(
        permission=action, scope=action
    )


# Every workspace-derived scope name, for the axis-collapse check in
# WardenConfig. A name in this set must never appear in platform_admin_roles.
ALL_ROLE_SCOPES: frozenset[str] = frozenset(
    scope for scopes in ROLE_SCOPES.values() for scope in scopes
)


def normalize_role_name(value: object) -> str:
    """Fold a role or claim value to its comparable form.

    Keycloak emits group *paths*, so a group named ``admin`` arrives as
    ``"/admin"``. Dropping the leading slashes makes the two notations the same
    name without collapsing nested groups: ``"/eng/admin"`` stays distinct from
    ``"admin"``.

    Applied to BOTH sides of every comparison — the claim value and the
    configured role name. Normalizing only the claim side is what let a
    configured ``Admin`` silently never match a ``/admin`` group.

    Must be idempotent: claim values are normalized once when gathered and
    again inside :func:`resolve_platform_role`, so a fold that changes a
    value on the second pass makes the two sides disagree.
    """
    return str(value).lower().lstrip("/")


def resolve_platform_role(
    claim_values: Iterable[object], admin_roles: Iterable[str]
) -> PlatformRole:
    """Resolve a principal's platform role from verified identity claims.

    **This is the one platform-role decision in Warden.** Both the role written
    to ``users.role`` (which the UI reads to decide whether to render the
    platform-admin surface) and the gate behind every button on that surface
    call it, over the same claim evidence, with the same normalization. Two
    evaluators is how you get an admin UI in which every operation 403s.

    Platform role comes from the identity provider — Keycloak realm roles or
    groups, Cognito groups, or the role segment of a ``client_credentials``
    scope on the one resource server named by
    ``WardenConfig.platform_scope_resource_server`` — never from workspace
    membership. A workspace ``owner`` holds ``manage`` inside its own workspace
    and is still :attr:`PlatformRole.NONE`.

    Which means ``admin_roles`` must never name a scope from ``ROLE_SCOPES``.
    The two vocabularies overlap (``read``, ``write`` appear in both the
    workspace roles and the ``fangorn-api`` resource server's scopes), so a
    scope name in ``platform_admin_roles`` collapses the axes — see the
    validator on :class:`~fangorn.warden.config.WardenConfig`, which rejects it.

    Args:
        claim_values: Candidate role/group names from the principal's verified
            claims (``JWTClaims.platform_claim_values``).
        admin_roles: Effective role/group names configured as admin-granting.
            Provider mappings default to ``WardenConfig.platform_admin_roles``
            and may explicitly override it.

    Returns:
        :attr:`PlatformRole.ADMIN` if any claim value matches a configured admin
        role, else :attr:`PlatformRole.NONE`. Fails closed: an empty
        ``admin_roles`` grants nothing.
    """
    admin = {normalize_role_name(r) for r in admin_roles}
    if not admin:
        return PlatformRole.NONE
    if any(normalize_role_name(v) in admin for v in claim_values):
        return PlatformRole.ADMIN
    return PlatformRole.NONE


def action_allowed(role: str, action: str) -> bool:
    """Check if a role permits a given action.

    Args:
        role: Workspace role (viewer, member, owner).
        action: Action being requested (read, write, execute, manage).

    Returns:
        True if the role permits the action, False otherwise.
        Unknown roles are denied by default.
    """
    allowed = ROLE_PERMISSIONS.get(role, set())
    return "*" in allowed or action in allowed


def scope_allowed(role: str, scope: str) -> bool:
    """Check if a role permits a given scope on token exchange.

    Args:
        role: Workspace role.
        scope: Scope being requested.

    Returns:
        True if the role permits the scope, False otherwise.
    """
    allowed = ROLE_SCOPES.get(role, set())
    return "*" in allowed or scope in allowed

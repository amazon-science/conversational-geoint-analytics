"""Tests for role-action permission maps.

Verifies the static ROLE_PERMISSIONS and ROLE_SCOPES maps and
the action_allowed/scope_allowed helper functions.
"""

import pytest

from fangorn.warden.auth.permissions import (
    ROLE_PERMISSIONS,
    ROLE_SCOPES,
    action_allowed,
    scope_allowed,
)


class TestRolePermissions:
    """Tests for ROLE_PERMISSIONS map and action_allowed()."""

    @pytest.mark.parametrize(
        "role,action,expected",
        [
            # viewer: read only
            ("viewer", "read", True),
            ("viewer", "write", False),
            ("viewer", "execute", False),
            ("viewer", "manage", False),
            # member: read, write, execute
            ("member", "read", True),
            ("member", "write", True),
            ("member", "execute", True),
            ("member", "manage", False),
            # owner: read, write, execute, manage
            ("owner", "read", True),
            ("owner", "write", True),
            ("owner", "execute", True),
            ("owner", "manage", True),
        ],
    )
    def test_action_allowed(self, role, action, expected):
        assert action_allowed(role, action) is expected

    def test_unknown_role_denied(self):
        assert action_allowed("unknown_role", "read") is False
        assert action_allowed("", "read") is False

    def test_role_permissions_maps_all_expected_roles(self):
        expected_roles = {"viewer", "member", "owner"}
        assert set(ROLE_PERMISSIONS.keys()) == expected_roles


class TestRoleScopes:
    """Tests for ROLE_SCOPES map and scope_allowed()."""

    @pytest.mark.parametrize(
        "role,scope,expected",
        [
            ("viewer", "read", True),
            ("viewer", "write", False),
            ("member", "execute", True),
            ("owner", "manage", True),
        ],
    )
    def test_scope_allowed(self, role, scope, expected):
        assert scope_allowed(role, scope) is expected

    def test_scope_map_mirrors_permissions(self):
        assert set(ROLE_SCOPES.keys()) == set(ROLE_PERMISSIONS.keys())
        for role in ROLE_PERMISSIONS:
            assert ROLE_SCOPES[role] == ROLE_PERMISSIONS[role]

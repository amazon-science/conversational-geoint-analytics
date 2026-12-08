"""Tests for the role mapper.

Covers:
- Both providers (Keycloak, Cognito) with realistic token payloads
- Every claim path exercised individually
- Case sensitivity, scalar vs list values, nested path traversal
- Custom mapping overrides (admin groups, email domain)
- Defensive behaviour: malformed claims, missing keys, wrong types
- Property-based testing with Hypothesis for fuzz robustness
- Agreement with WardenConfig.platform_admin_roles, the gate on the other
  side of every button the resolved role unlocks

The central negative case is TestKeycloakDefaultRoles: Keycloak grants every
user in a realm ``manage-account`` on its built-in ``account`` client, so
nothing about that client may resolve to admin.
"""

import string

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fangorn.heartwood.utils.context import PlatformRole
from fangorn.warden.api.main import build_role_mappings
from fangorn.warden.auth.permissions import normalize_role_name
from fangorn.warden.auth.role_mapper import (
    DEFAULT_ROLE_MAPPINGS,
    PlatformRoleUnavailable,
    RoleMapper,
    RoleMappingConfig,
    _get_value_at_path,
    is_interactive_platform_eligible,
    resolve_interactive_platform_role,
)
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.config import WardenConfig


@pytest.fixture
def mapper():
    return RoleMapper()


# ---------------------------------------------------------------------------
# Realistic token payloads (sampled from actual IdP responses)
# ---------------------------------------------------------------------------

KEYCLOAK_ADMIN_TOKEN = {
    "exp": 1715000000,
    "iat": 1714999000,
    "jti": "abc123",
    "iss": "http://keycloak:8080/realms/fangorn",
    "aud": "account",
    "sub": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "typ": "Bearer",
    "azp": "fangorn-ui",
    "session_state": "abc",
    "acr": "1",
    "realm_access": {
        "roles": [
            "admin",
            "default-roles-fangorn",
            "offline_access",
            "uma_authorization",
        ]
    },
    "resource_access": {
        "fangorn-ui": {"roles": ["admin"]},
        "account": {"roles": ["manage-account", "view-profile"]},
    },
    "scope": "openid profile email",
    "sid": "abc",
    "email_verified": True,
    "name": "Admin User",
    "preferred_username": "admin",
    "given_name": "Admin",
    "family_name": "User",
    "email": "admin@example.com",
    "groups": ["/admin", "/developers"],
}

# A stock realm member: default roles only. The account-client roles below are
# what default-roles-<realm> grants everyone, verified against a live Keycloak
# 26 realm — they are not evidence of any privilege.
KEYCLOAK_REGULAR_TOKEN = {
    "exp": 1715000000,
    "iat": 1714999000,
    "iss": "http://keycloak:8080/realms/fangorn",
    "sub": "e23ac10b-58cc-4372-a567-0e02b2c3d480",
    "realm_access": {
        "roles": ["default-roles-fangorn", "offline_access", "uma_authorization"]
    },
    "resource_access": {"account": {"roles": ["manage-account", "view-profile"]}},
    "scope": "openid profile email",
    "email": "user@example.com",
    "preferred_username": "regular_user",
    "groups": ["/developers"],
}

COGNITO_ADMIN_TOKEN = {
    "sub": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "cognito:groups": ["admin", "Users"],
    "iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
    "client_id": "fangorn-app",
    "origin_jti": "xyz",
    "token_use": "access",
    "scope": "openid profile email",
    "auth_time": 1714999000,
    "exp": 1715000000,
    "iat": 1714999000,
    "jti": "def456",
    "username": "admin@company.com",
    "email": "admin@company.com",
}

COGNITO_REGULAR_TOKEN = {
    "sub": "b2c3d4e5-f6a7-8901-bcde-f12345678901",
    "cognito:groups": ["Users"],
    "iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
    "client_id": "fangorn-app",
    "token_use": "access",
    "email": "user@external.com",
}


# ---------------------------------------------------------------------------
# Keycloak tests
# ---------------------------------------------------------------------------


class TestKeycloakRealisticPayloads:
    def test_full_admin_token(self, mapper):
        assert mapper.resolve("keycloak", KEYCLOAK_ADMIN_TOKEN) == "admin"

    def test_full_regular_token(self, mapper):
        assert mapper.resolve("keycloak", KEYCLOAK_REGULAR_TOKEN) == "user"


class TestKeycloakDefaultRoles:
    """A realm's default roles must never resolve to admin.

    ``default-roles-<realm>`` is a composite Keycloak grants to every user it
    creates — through the admin console, self-registration, LDAP federation or
    identity brokering. On a live Keycloak 26 realm it expands to
    ``offline_access``, ``uma_authorization`` and the ``account`` client roles
    ``view-profile`` and ``manage-account``. Treating any of those as a
    platform role makes every member of the realm a platform admin.
    """

    @pytest.mark.parametrize(
        "role", ["default-roles-fangorn", "offline_access", "uma_authorization"]
    )
    def test_default_realm_roles_are_not_admin(self, mapper, role):
        claims = {"realm_access": {"roles": [role]}}
        assert mapper.resolve("keycloak", claims) == "user"

    @pytest.mark.parametrize("role", ["manage-account", "view-profile"])
    def test_builtin_account_client_roles_are_not_admin(self, mapper, role):
        claims = {"resource_access": {"account": {"roles": [role]}}}
        assert mapper.resolve("keycloak", claims) == "user"

    def test_account_client_is_not_a_consulted_claim_path(self):
        """The built-in account client is not read at all, whatever it holds."""
        assert (
            "resource_access.account.roles"
            not in DEFAULT_ROLE_MAPPINGS["keycloak"].claim_paths
        )

    def test_keycloak_realm_management_roles_are_not_admin(self, mapper):
        """Administering Keycloak is not a grant on Fangorn.

        ``manage-users`` and friends live on Keycloak's own
        ``realm-management`` client. Whoever holds them can edit the
        directory; that says nothing about platform privileges here.
        """
        claims = {
            "realm_access": {"roles": ["manage-users"]},
            "resource_access": {
                "realm-management": {"roles": ["manage-users", "realm-admin"]}
            },
        }
        assert mapper.resolve("keycloak", claims) == "user"


class TestKeycloakClaimPaths:
    """Test each configured claim path independently."""

    def test_groups_claim_slash_admin(self, mapper):
        assert mapper.resolve("keycloak", {"groups": ["/admin"]}) == "admin"

    def test_groups_claim_admin(self, mapper):
        assert mapper.resolve("keycloak", {"groups": ["admin"]}) == "admin"

    def test_realm_access_roles_admin(self, mapper):
        assert (
            mapper.resolve("keycloak", {"realm_access": {"roles": ["admin"]}})
            == "admin"
        )

    def test_resource_access_fangorn_ui_roles(self, mapper):
        claims = {"resource_access": {"fangorn-ui": {"roles": ["admin"]}}}
        assert mapper.resolve("keycloak", claims) == "admin"

    def test_first_matching_path_wins(self, mapper):
        claims = {
            "groups": ["admin"],
            "realm_access": {"roles": ["user-only"]},
        }
        assert mapper.resolve("keycloak", claims) == "admin"

    def test_later_path_still_works(self, mapper):
        claims = {
            "groups": ["developers"],
            "realm_access": {"roles": ["view-only"]},
            "resource_access": {"fangorn-ui": {"roles": ["admin"]}},
        }
        assert mapper.resolve("keycloak", claims) == "admin"


class TestKeycloakAdminGroups:
    """Only the platform role name grants admin — no aliases."""

    @pytest.mark.parametrize("admin_value", ["admin", "/admin"])
    def test_each_admin_group_recognized(self, mapper, admin_value):
        assert mapper.resolve("keycloak", {"groups": [admin_value]}) == "admin"

    @pytest.mark.parametrize(
        "non_admin",
        [
            "user",
            "viewer",
            "developer",
            "offline_access",
            "uma_authorization",
            "default-roles",
            # Aliases the /authorize gate would not honour either, so the UI
            # must not offer an admin surface for them.
            "administrator",
            "super-admin",
            "admins",
            "sysadmin",
            "admin-readonly",
            "non-admin",
            # A nested group named admin is a different group, not this one.
            "/eng/admin",
        ],
    )
    def test_non_admin_groups_rejected(self, mapper, non_admin):
        assert mapper.resolve("keycloak", {"groups": [non_admin]}) == "user"


class TestKeycloakCaseSensitivity:
    @pytest.mark.parametrize("variant", ["ADMIN", "Admin", "aDmIn", "/ADMIN", "/Admin"])
    def test_case_insensitive_admin_match(self, mapper, variant):
        assert mapper.resolve("keycloak", {"groups": [variant]}) == "admin"


# ---------------------------------------------------------------------------
# Cognito tests
# ---------------------------------------------------------------------------


class TestCognitoRealisticPayloads:
    def test_full_admin_token(self, mapper):
        assert mapper.resolve("cognito", COGNITO_ADMIN_TOKEN) == "admin"

    def test_full_regular_token(self, mapper):
        assert mapper.resolve("cognito", COGNITO_REGULAR_TOKEN) == "user"


class TestCognitoClaimPaths:
    def test_cognito_groups(self, mapper):
        assert mapper.resolve("cognito", {"cognito:groups": ["admin"]}) == "admin"

    def test_custom_groups(self, mapper):
        assert mapper.resolve("cognito", {"custom:groups": ["admin"]}) == "admin"

    def test_plain_groups(self, mapper):
        assert mapper.resolve("cognito", {"groups": ["admin"]}) == "admin"

    def test_custom_role_claim(self, mapper):
        assert mapper.resolve("cognito", {"custom:role": "admin"}) == "admin"

    @pytest.mark.parametrize("group", ["Admins", "Administrators"])
    def test_pluralised_group_names_are_not_admin(self, mapper, group):
        """A pool group named Admins is not the platform role named admin.

        JWTValidator copies cognito:groups straight into platform_roles, so
        only a group named exactly ``admin`` satisfies /authorize. A pool that
        really does name it ``Admins`` sets
        WARDEN_ROLE_MAPPING_COGNITO_ADMIN_GROUPS *and* platform_admin_roles.
        """
        assert mapper.resolve("cognito", {"cognito:groups": [group]}) == "user"


class TestCognitoCustomRole:
    """custom:role is a direct assignment, but only of a platform role."""

    def test_custom_role_admin_grants_admin(self, mapper):
        claims = {"custom:role": "admin", "cognito:groups": ["Users"]}
        assert mapper.resolve("cognito", claims) == "admin"

    def test_custom_role_overrides_groups(self, mapper):
        claims = {"custom:role": "reviewer", "cognito:groups": ["admin"]}
        assert mapper.resolve("cognito", claims) == "user"

    def test_arbitrary_value_does_not_become_the_role(self, mapper):
        """An attribute value is not a role.

        Returning it verbatim wrote strings like "data-scientist" into
        users.role — a role no gate recognises and no grant confers.
        """
        assert mapper.resolve("cognito", {"custom:role": "data-scientist"}) == "user"

    def test_empty_custom_role_falls_through(self, mapper):
        claims = {"custom:role": "", "cognito:groups": ["admin"]}
        assert mapper.resolve("cognito", claims) == "admin"


class TestCognitoExclusiveCustomRole:
    """``custom:role`` is a direct assignment, so it decides on its own.

    The precedence lives in ``gather_platform_claim_values``, which BOTH the
    ``users.role`` write and the ``/authorize`` gate read, so a user demoted by
    ``custom:role`` cannot be an admin to one and not the other.
    """

    @pytest.fixture
    def exclusive_mapper(self):
        config = RoleMappingConfig(
            claim_paths=["cognito:groups"],
            admin_groups=["admin"],
            exclusive_claim_path="custom:role",
        )
        return RoleMapper({"cognito": config})

    def test_custom_role_admin_grants_admin(self, exclusive_mapper):
        claims = {"custom:role": "admin", "cognito:groups": ["Users"]}
        assert exclusive_mapper.resolve("cognito", claims) == "admin"

    def test_custom_role_shadows_an_admin_group(self, exclusive_mapper):
        """A demotion must win over group membership, not lose to it."""
        claims = {"custom:role": "viewer", "cognito:groups": ["admin"]}
        assert exclusive_mapper.resolve("cognito", claims) == "user"

    def test_empty_custom_role_does_not_shadow(self, exclusive_mapper):
        """An empty attribute is absence, not a demotion."""
        claims = {"custom:role": "", "cognito:groups": ["admin"]}
        assert exclusive_mapper.resolve("cognito", claims) == "admin"

    def test_absent_custom_role_falls_back_to_groups(self, exclusive_mapper):
        assert exclusive_mapper.resolve("cognito", {"cognito:groups": ["admin"]}) == (
            "admin"
        )


class TestCognitoAdminGroups:
    @pytest.mark.parametrize("group", ["admin", "ADMIN", "Admin"])
    def test_each_admin_group_recognized(self, mapper, group):
        assert mapper.resolve("cognito", {"cognito:groups": [group]}) == "admin"


# ---------------------------------------------------------------------------
# Unknown / unconfigured providers
# ---------------------------------------------------------------------------


class TestUnknownProvider:
    def test_returns_user_regardless_of_claims(self, mapper):
        assert mapper.resolve("unknown", {"roles": ["admin"]}) == "user"

    def test_empty_string_provider(self, mapper):
        assert mapper.resolve("", {"admin": True}) == "user"

    def test_none_safe_claims(self, mapper):
        assert mapper.resolve("keycloak", {}) == "user"


# ---------------------------------------------------------------------------
# Custom mapping configuration
# ---------------------------------------------------------------------------


class TestCustomMappings:
    def test_override_admin_groups_replaces_defaults(self):
        config = RoleMappingConfig(
            claim_paths=["groups"], admin_groups=["custom-admin"]
        )
        mapper = RoleMapper({"keycloak": config})
        assert mapper.resolve("keycloak", {"groups": ["custom-admin"]}) == "admin"
        assert mapper.resolve("keycloak", {"groups": ["admin"]}) == "user"

    def test_override_preserves_other_providers(self):
        config = RoleMappingConfig(
            claim_paths=["groups"], admin_groups=["custom-admin"]
        )
        mapper = RoleMapper({
            "keycloak": config,
            **{k: v for k, v in DEFAULT_ROLE_MAPPINGS.items() if k != "keycloak"},
        })
        assert mapper.resolve("cognito", {"cognito:groups": ["admin"]}) == "admin"

    def test_custom_claim_paths(self):
        config = RoleMappingConfig(
            claim_paths=["custom.nested.roles", "flat_roles"],
            admin_groups=["superuser"],
        )
        mapper = RoleMapper({"custom-idp": config})
        claims = {"custom": {"nested": {"roles": ["superuser"]}}}
        assert mapper.resolve("custom-idp", claims) == "admin"

    def test_empty_admin_groups_always_returns_user(self):
        config = RoleMappingConfig(claim_paths=["groups"], admin_groups=[])
        mapper = RoleMapper({"keycloak": config})
        assert mapper.resolve("keycloak", {"groups": ["admin"]}) == "user"

    def test_empty_claim_paths_always_returns_user(self):
        config = RoleMappingConfig(claim_paths=[], admin_groups=["admin"])
        mapper = RoleMapper({"keycloak": config})
        assert mapper.resolve("keycloak", {"groups": ["admin"]}) == "user"


# ---------------------------------------------------------------------------
# Helper unit tests
# ---------------------------------------------------------------------------


class TestGetValueAtPath:
    def test_simple_key(self):
        assert _get_value_at_path({"a": 1}, "a") == 1

    def test_nested_path(self):
        assert _get_value_at_path({"a": {"b": {"c": 3}}}, "a.b.c") == 3

    def test_missing_key_returns_none(self):
        assert _get_value_at_path({"a": 1}, "b") is None

    def test_missing_nested_key_returns_none(self):
        assert _get_value_at_path({"a": {"b": 1}}, "a.c") is None

    def test_none_intermediate_returns_none(self):
        assert _get_value_at_path({"a": None}, "a.b") is None

    def test_non_dict_intermediate_returns_none(self):
        assert _get_value_at_path({"a": [1, 2, 3]}, "a.b") is None

    def test_empty_dict(self):
        assert _get_value_at_path({}, "a") is None

    def test_returns_list_value(self):
        assert _get_value_at_path({"a": [1, 2]}, "a") == [1, 2]

    def test_returns_dict_value(self):
        assert _get_value_at_path({"a": {"b": 1}}, "a") == {"b": 1}

    def test_colon_in_key(self):
        # Cognito uses "cognito:groups" as a flat key, not a nested path
        # The path separator is "." not ":"
        assert _get_value_at_path({"cognito:groups": ["Users"]}, "cognito:groups") == [
            "Users"
        ]


class TestNormalize:
    def test_lowercases(self):
        assert normalize_role_name("ADMIN") == "admin"

    def test_strips_keycloak_group_path_prefix(self):
        assert normalize_role_name("/admin") == "admin"

    def test_strips_all_leading_slashes_so_the_fold_is_idempotent(self):
        assert normalize_role_name("//admin") == "admin"
        assert normalize_role_name(normalize_role_name("//admin")) == "admin"

    def test_keeps_interior_slashes(self):
        assert normalize_role_name("/eng/admin") == "eng/admin"

    def test_stringifies_non_strings(self):
        assert normalize_role_name(42) == "42"
        assert normalize_role_name(True) == "true"
        assert normalize_role_name(None) == "none"


# ---------------------------------------------------------------------------
# Edge cases and defensive behaviour
# ---------------------------------------------------------------------------


class TestEdgeCases:
    def test_scalar_string_claim_treated_as_single_value(self, mapper):
        assert mapper.resolve("keycloak", {"groups": "admin"}) == "admin"

    def test_integer_claim_value_stringified(self, mapper):
        config = RoleMappingConfig(claim_paths=["code"], admin_groups=["42"])
        mapper = RoleMapper({"test": config})
        assert mapper.resolve("test", {"code": 42}) == "admin"

    def test_boolean_claim_value_stringified(self, mapper):
        config = RoleMappingConfig(claim_paths=["flag"], admin_groups=["true"])
        mapper = RoleMapper({"test": config})
        assert mapper.resolve("test", {"flag": True}) == "admin"

    def test_deeply_nested_four_levels(self, mapper):
        claims = {"resource_access": {"fangorn-ui": {"roles": ["admin"]}}}
        assert mapper.resolve("keycloak", claims) == "admin"

    def test_none_in_claim_list_skipped(self, mapper):
        claims = {"groups": [None, "admin"]}
        assert mapper.resolve("keycloak", claims) == "admin"

    def test_empty_list_claim(self, mapper):
        assert mapper.resolve("keycloak", {"groups": []}) == "user"

    def test_empty_string_in_list(self, mapper):
        assert mapper.resolve("keycloak", {"groups": [""]}) == "user"

    def test_whitespace_not_trimmed(self, mapper):
        assert mapper.resolve("keycloak", {"groups": [" admin "]}) == "user"

    def test_multiple_providers_same_mapper_isolated(self, mapper):
        keycloak_claims = {"groups": ["admin"]}
        cognito_claims = {"groups": ["admin"]}
        assert mapper.resolve("keycloak", keycloak_claims) == "admin"
        assert mapper.resolve("cognito", cognito_claims) == "admin"

    def test_claims_with_extra_keys_ignored(self, mapper):
        claims = {
            "groups": ["admin"],
            "extra_key": "value",
            "nested": {"deep": True},
        }
        assert mapper.resolve("keycloak", claims) == "admin"


class TestAdversarialPayloads:
    """Large/adversarial claim payloads.

    Relocated from the deleted /api/v1/roles/resolve endpoint tests —
    the endpoint is gone but RoleMapper.resolve still sees raw IdP claims
    via the /account path.
    """

    def test_many_groups(self, mapper):
        claims = {"groups": [f"group-{i}" for i in range(100)] + ["admin"]}
        assert mapper.resolve("keycloak", claims) == "admin"

    def test_deeply_nested_claims_return_user(self, mapper):
        claims = {"a": {"b": {"c": {"d": {"e": "value"}}}}}
        assert mapper.resolve("keycloak", claims) == "user"

    def test_large_claim_values(self, mapper):
        claims = {"groups": ["x" * 10000]}
        assert mapper.resolve("keycloak", claims) == "user"

    def test_unicode_zero_width_space_does_not_match(self, mapper):
        claims = {"groups": ["admin​"]}  # zero-width space — should NOT match
        assert mapper.resolve("keycloak", claims) == "user"

    def test_many_fields_in_claims(self, mapper):
        claims = {f"field_{i}": f"value_{i}" for i in range(200)}
        claims["groups"] = ["admin"]
        assert mapper.resolve("keycloak", claims) == "admin"


# ---------------------------------------------------------------------------
# Agreement with the /authorize gate
# ---------------------------------------------------------------------------


class TestPlatformAdminRoleAgreement:
    """The resolved role must be one /authorize would also honour.

    ``resolve()`` writes ``users.role``, which the UI reads for ``isAdmin``.
    ``/authorize`` independently checks ``platform_roles`` against
    ``platform_admin_roles``. If the two sets diverge, a user is shown an admin
    surface whose every call 403s.
    """

    def test_wiring_seeds_admin_groups_from_platform_admin_roles(self):
        config = WardenConfig(
            database_url="postgresql://localhost/test",
            platform_admin_roles=["platform-operator"],
        )
        mappings = build_role_mappings(config)

        assert mappings["keycloak"].admin_groups == ["platform-operator"]
        assert mappings["cognito"].admin_groups == ["platform-operator"]

        mapper = RoleMapper(mappings)
        assert mapper.resolve("keycloak", {"groups": ["/platform-operator"]}) == "admin"
        assert mapper.resolve("keycloak", {"groups": ["admin"]}) == "user"

    @pytest.mark.parametrize("provider", ["keycloak", "cognito"])
    def test_explicit_override_wins(self, provider):
        config = WardenConfig(**{
            "database_url": "postgresql://localhost/test",
            "platform_admin_roles": ["admin"],
            f"role_mapping_{provider}_admin_groups": ["Directory-Admins"],
        })
        assert build_role_mappings(config)[provider].admin_groups == [
            "Directory-Admins"
        ]

    @pytest.mark.parametrize("provider", ["keycloak", "cognito"])
    def test_an_explicit_empty_override_disables_group_matching(self, provider):
        """``[]`` means "no group confers admin" and must be honoured as such.

        Selected with ``is not None``: the previous ``override or
        platform_admin_roles`` swallowed the one value whose whole purpose is to
        turn group matching off, silently falling through to
        ``platform_admin_roles`` and granting the opposite of what was asked for.
        """
        config = WardenConfig(**{
            "database_url": "postgresql://localhost/test",
            "platform_admin_roles": ["admin"],
            f"role_mapping_{provider}_admin_groups": [],
        })
        mappings = build_role_mappings(config)

        assert mappings[provider].admin_groups == []
        # And it must actually deny, not merely record an empty list.
        mapper = RoleMapper(mappings)
        assert mapper.resolve(provider, {"groups": ["admin"]}) == "user"

    @pytest.mark.parametrize("provider", ["keycloak", "cognito"])
    def test_an_empty_override_leaves_the_other_provider_alone(self, provider):
        """Disabling one directory must not disable the other."""
        other = "cognito" if provider == "keycloak" else "keycloak"
        config = WardenConfig(**{
            "database_url": "postgresql://localhost/test",
            "platform_admin_roles": ["admin"],
            f"role_mapping_{provider}_admin_groups": [],
        })
        assert build_role_mappings(config)[other].admin_groups == ["admin"]

    def test_wiring_preserves_the_default_claim_paths(self):
        config = WardenConfig(database_url="postgresql://localhost/test")
        mappings = build_role_mappings(config)
        for provider, default in DEFAULT_ROLE_MAPPINGS.items():
            assert mappings[provider].claim_paths == default.claim_paths

    def test_wiring_preserves_cognito_custom_role_precedence(self):
        """Rebuilding admin groups must not drop Cognito's direct-role override."""
        config = WardenConfig(database_url="postgresql://localhost/test")
        mappings = build_role_mappings(config)

        assert mappings["cognito"].exclusive_claim_path == "custom:role"
        mapper = RoleMapper(mappings)
        claims = {"custom:role": "viewer", "cognito:groups": ["admin"]}
        assert mapper.resolve("cognito", claims) == "user"

    def test_standalone_defaults_match_the_config_default(self):
        """A bare RoleMapper() agrees with an unconfigured WardenConfig."""
        expected = WardenConfig(
            database_url="postgresql://localhost/test"
        ).platform_admin_roles
        for provider, config in DEFAULT_ROLE_MAPPINGS.items():
            assert config.admin_groups == expected, provider


# ---------------------------------------------------------------------------
# Property-based tests (Hypothesis)
# ---------------------------------------------------------------------------


# Strategy: generate arbitrary claim dicts
claim_values = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        st.text(alphabet=string.ascii_letters + string.digits + "-_/:.@", max_size=30),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=5),
        st.dictionaries(
            st.text(
                alphabet=string.ascii_letters + string.digits + "-_:.",
                min_size=1,
                max_size=20,
            ),
            children,
            max_size=5,
        ),
    ),
    max_leaves=20,
)

providers = st.sampled_from(["keycloak", "cognito", "unknown", ""])


class TestPropertyBased:
    @given(
        provider=providers,
        claims=st.dictionaries(
            st.text(
                alphabet=string.ascii_letters + string.digits + "-_:.",
                min_size=1,
                max_size=20,
            ),
            claim_values,
            max_size=10,
        ),
    )
    @settings(max_examples=200)
    def test_never_raises(self, provider, claims):
        """RoleMapper.resolve must never raise regardless of input."""
        mapper = RoleMapper()
        result = mapper.resolve(provider, claims)
        assert isinstance(result, str)
        assert len(result) > 0

    @given(
        provider=providers,
        claims=st.dictionaries(
            st.text(
                alphabet=string.ascii_letters + string.digits + "-_:.",
                min_size=1,
                max_size=20,
            ),
            claim_values,
            max_size=10,
        ),
    )
    @settings(max_examples=200)
    def test_result_is_always_admin_or_user(self, provider, claims):
        """No claim value can become the role, including custom:role."""
        mapper = RoleMapper()
        assert mapper.resolve(provider, claims) in ("admin", "user")

    @given(
        admin_groups=st.lists(
            st.text(
                alphabet=string.ascii_letters + string.digits + "-_/",
                min_size=1,
                max_size=20,
            ),
            min_size=1,
            max_size=5,
        ),
        group_value=st.text(
            alphabet=string.ascii_letters + string.digits + "-_/",
            min_size=1,
            max_size=20,
        ),
    )
    @settings(max_examples=100)
    def test_case_insensitive_invariant(self, admin_groups, group_value):
        """If a value matches an admin group case-insensitively, result is admin."""
        config = RoleMappingConfig(claim_paths=["groups"], admin_groups=admin_groups)
        mapper = RoleMapper({"test": config})
        # Pick a group and change its case
        target = admin_groups[0]
        claims = {"groups": [target.upper()]}
        result = mapper.resolve("test", claims)
        assert result == "admin"


# ---------------------------------------------------------------------------
# DEFAULT_ROLE_MAPPINGS integrity
# ---------------------------------------------------------------------------


class TestDefaultMappingsIntegrity:
    def test_all_expected_providers_present(self):
        assert set(DEFAULT_ROLE_MAPPINGS.keys()) == {"keycloak", "cognito"}

    def test_all_providers_have_claim_paths(self):
        for provider, config in DEFAULT_ROLE_MAPPINGS.items():
            assert len(config.claim_paths) > 0, f"{provider} has no claim_paths"

    def test_all_providers_have_admin_groups(self):
        for provider, config in DEFAULT_ROLE_MAPPINGS.items():
            assert len(config.admin_groups) > 0, f"{provider} has no admin_groups"

    def test_keycloak_claim_paths(self):
        assert DEFAULT_ROLE_MAPPINGS["keycloak"].claim_paths == [
            "groups",
            "realm_access.roles",
            "resource_access.fangorn-ui.roles",
        ]

    def test_cognito_claim_paths(self):
        assert DEFAULT_ROLE_MAPPINGS["cognito"].claim_paths == [
            "cognito:groups",
            "custom:groups",
            "groups",
        ]

    def test_no_provider_internal_clients_are_consulted(self):
        """Only Fangorn's own client may contribute a platform role.

        Keycloak's ``account`` and ``realm-management`` clients grant roles
        about administering Keycloak itself, and ``account`` grants them to
        everyone.
        """
        for provider, config in DEFAULT_ROLE_MAPPINGS.items():
            for path in config.claim_paths:
                assert "resource_access.account" not in path, provider
                assert "resource_access.realm-management" not in path, provider


class TestIsInteractivePlatformEligible:
    """The gate deciding whether an execution token may have its platform role
    re-resolved from ``users.role``.

    Both conjuncts are security guards: only a live-browser session
    (``warden:interactive`` True AND no ``warden:delegate_id``) is eligible, so
    unattended or delegated code cannot inherit its grantor's platform reach. The
    truth table pins BOTH — dropping either conjunct, or flipping ``and`` to
    ``or``, flips a case below.
    """

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"warden:interactive": True}, True),
            ({"warden:interactive": True, "warden:delegate_id": None}, True),
            # Delegate present → ineligible even though interactive is True.
            # This is the conjunct with no other coverage; a regression that
            # dropped it would otherwise pass CI silently.
            (
                {
                    "warden:interactive": True,
                    "warden:delegate_id": "entmoot-scheduler",
                },
                False,
            ),
            ({"warden:interactive": False}, False),
            ({}, False),
            # `is True`, not merely truthy — a stringy/int claim is not eligible.
            ({"warden:interactive": "yes"}, False),
            ({"warden:interactive": 1}, False),
            # Non-delegated but non-interactive stays ineligible: guards against
            # an `and` → `or` regression, which would make this True.
            ({"warden:delegate_id": None}, False),
        ],
    )
    def test_truth_table(self, payload, expected):
        assert is_interactive_platform_eligible(payload) is expected

    def test_interactive_and_delegated_token_is_ineligible_end_to_end(self):
        """A token that is BOTH interactive and delegated is rejected by the gate.

        The exchange never mints one (``_authorize_and_sign`` forces
        ``interactive=False`` whenever a delegate is present), but ``TokenSigner``
        can produce the combination directly — so the gate, not the caller, must
        be what refuses it. Without the delegate conjunct a delegated run could
        inherit a human's platform authority.
        """
        signer = TokenSigner()
        token = signer.sign(
            subject="admin-user",
            workspace_id="ws-owned",
            scopes=["read"],
            delegate_id="entmoot-scheduler",
            interactive=True,
        )
        payload = signer.verify(token)
        # Both claims really are present on the wire...
        assert payload["warden:interactive"] is True
        assert payload["warden:delegate_id"] == "entmoot-scheduler"
        # ...and the gate still refuses eligibility.
        assert is_interactive_platform_eligible(payload) is False


class TestResolveInteractivePlatformRole:
    """One unreadable ``users.role`` must produce one verdict everywhere.

    The resolver either answers the stored decision or raises
    :class:`PlatformRoleUnavailable`. It used to swallow a store failure to
    :attr:`PlatformRole.NONE`, which meant /ext-authz answered 503 at /grafana
    while /authorize allowed the session with no platform role, so every
    in-process admin route 403'd — "we cannot tell" reported as "you are not an
    admin", for the same blip.
    """

    class _Store:
        """Minimal :class:`SupportsPlatformRole` — returns or raises."""

        def __init__(self, stored: str | None = None, error: Exception | None = None):
            self.stored = stored
            self.error = error
            self.calls: list[str] = []

        async def get_platform_role(self, user_id: str) -> str | None:
            self.calls.append(user_id)
            if self.error is not None:
                raise self.error
            return self.stored

    @pytest.mark.parametrize(
        ("stored", "expected"),
        [
            ("admin", PlatformRole.ADMIN),
            ("ADMIN", PlatformRole.ADMIN),
            ("/admin", PlatformRole.ADMIN),
            ("user", PlatformRole.NONE),
            ("", PlatformRole.NONE),
            (None, PlatformRole.NONE),
        ],
    )
    async def test_stored_role_decides(self, stored, expected):
        store = self._Store(stored=stored)

        assert await resolve_interactive_platform_role(store, "user-1") is expected
        assert store.calls == ["user-1"]

    async def test_store_failure_raises_unavailable(self):
        """A failed read is not a resolved role, so it must not return one."""
        store = self._Store(error=RuntimeError("users table unavailable"))

        with pytest.raises(PlatformRoleUnavailable) as excinfo:
            await resolve_interactive_platform_role(
                store, "user-1", log_context="test: "
            )

        assert "user-1" in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, RuntimeError)

    async def test_missing_store_raises_unavailable(self):
        """No store is the same unknown, permanently: still not "non-admin"."""
        with pytest.raises(PlatformRoleUnavailable):
            await resolve_interactive_platform_role(None, "user-1")

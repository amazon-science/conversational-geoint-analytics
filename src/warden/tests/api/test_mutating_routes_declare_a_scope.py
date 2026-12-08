"""Every Warden route that changes something declares the scope it needs.

What a person changes by hand (a workspace, its members, its permissions)
needs ``write``. These routes answer by the caller's role and never ask
``/authorize``, so the declaration is what keeps a scheduled run's token
(``read`` and ``execute``), which acts as its owner, from making the owner's
change. A route passes by declaring ``require_scope``, by admitting only the
UI's own identity client (a run never is that client), or by standing in the
reviewed set below with the gate it uses instead.
"""

from fangorn.heartwood.testing import unscoped_mutating_routes
from fangorn.warden.api.main import create_app
from fangorn.warden.config import WardenConfig

SCOPE_GATES = frozenset({"check_scope", "require_service_principal"})

# Every optional router mounted, so the guard sees the whole route table.
_ALL_ROUTERS = WardenConfig(
    database_url="postgresql://localhost/test", test_seed_enabled=True
)

DECISION = "an authorization decision; it changes nothing but the audit log"
MINT = "mints a token no wider than the credential the caller presents"
OTHER_GATES: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/authorize"): DECISION,
    ("POST", "/api/v1/ext-authz{path:path}"): DECISION,
    ("PUT", "/api/v1/ext-authz{path:path}"): DECISION,
    ("PATCH", "/api/v1/ext-authz{path:path}"): DECISION,
    ("DELETE", "/api/v1/ext-authz{path:path}"): DECISION,
    ("POST", "/api/v1/token/exchange"): MINT,
    ("POST", "/api/v1/token/service"): MINT,
    ("POST", "/api/v1/token/sessions"): MINT,
    ("POST", "/api/v1/executions/scheduled"): (
        "the scheduler's service scope, checked in the handler"
    ),
    ("POST", "/api/v1/workspaces/personal"): (
        "identity tokens only; every execution token is refused"
    ),
}


def _unscoped() -> set[tuple[str, str]]:
    return unscoped_mutating_routes(create_app(_ALL_ROUTERS), SCOPE_GATES)


class TestMutatingRoutesDeclareAScope:
    def test_every_mutating_route_declares_a_scope(self):
        assert _unscoped() - OTHER_GATES.keys() == set()

    def test_the_reviewed_set_names_only_unscoped_routes(self):
        assert OTHER_GATES.keys() - _unscoped() == set()

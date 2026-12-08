"""Every Xylem route that changes something declares the scope it needs.

What running code produces needs ``execute``; what a person changes by hand
needs ``write``. Warden's ``/authorize`` already refuses an unattended token an
action its scopes do not grant; the declaration is the second layer, and the
only one on a route that asks Warden nothing. A route passes by declaring
``require_scope``, by being a platform administrator's (a run never holds that
role), or by standing in the reviewed set below with the gate it uses instead.
"""

from fangorn.heartwood.testing import unscoped_mutating_routes
from fangorn.xylem.api.rest.main import create_app

SCOPE_GATES = frozenset({"check_scope", "check_platform_admin"})

OTHER_GATES: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/datasets/gc"): "service principals only",
}


def _unscoped() -> set[tuple[str, str]]:
    return unscoped_mutating_routes(create_app(), SCOPE_GATES)


class TestMutatingRoutesDeclareAScope:
    def test_every_mutating_route_declares_a_scope(self):
        assert _unscoped() - OTHER_GATES.keys() == set()

    def test_the_reviewed_set_names_only_unscoped_routes(self):
        assert OTHER_GATES.keys() - _unscoped() == set()

"""Every Entmoot route that changes something declares the scope it needs.

What running code produces needs ``execute``; what a person changes by hand
needs ``write``; chatting, and dismissing an alarm from one's own feed, which a
viewer does too, need ``read``. Warden's ``/authorize`` already refuses an
unattended token an action its scopes do not grant; the declaration is the
second layer, and the only one on a route that asks Warden nothing. A route
passes by declaring ``require_scope``, by being a platform administrator's (a
run never holds that role), or by standing in the reviewed set below with the
gate it uses instead.
"""

from fangorn.entmoot.api.main import create_app
from fangorn.heartwood.testing import unscoped_mutating_routes

SCOPE_GATES = frozenset({"check_scope", "check_platform_admin"})

OTHER_GATES: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/executions"): (
        "the scope its execution kind requires, checked in the handler"
    ),
}


def _unscoped() -> set[tuple[str, str]]:
    return unscoped_mutating_routes(create_app(), SCOPE_GATES)


class TestMutatingRoutesDeclareAScope:
    def test_every_mutating_route_declares_a_scope(self):
        assert _unscoped() - OTHER_GATES.keys() == set()

    def test_the_reviewed_set_names_only_unscoped_routes(self):
        assert OTHER_GATES.keys() - _unscoped() == set()

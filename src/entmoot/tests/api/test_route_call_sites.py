"""Every Entmoot route has a test that calls it.

Pins the set of routes that no unit or integration test calls to a reviewed
baseline (see ``fangorn.heartwood.testing.route_call_sites`` for what counts as a call
site). A new route without a test fails here; so does a baseline entry that has
since gained one — delete it, the baseline only shrinks.
"""

from pathlib import Path

from fangorn.entmoot.api.main import create_app
from fangorn.heartwood.testing import untested_routes

REPO_ROOT = Path(__file__).resolve().parents[4]
TEST_ROOTS = [
    REPO_ROOT / "src/entmoot/tests",
    REPO_ROOT / "packages/tests/integration",
]
#: Test files that name routes as data rather than call them.
ROUTE_LISTS = [
    Path(__file__),
    Path(__file__).with_name("test_mutating_routes_declare_a_scope.py"),
]

# Untested when this guard landed. Add a test and delete the entry; don't add
# entries for new routes.
BASELINE_UNTESTED: set[tuple[str, str]] = set()


def _untested() -> set[tuple[str, str]]:
    return untested_routes(create_app(), TEST_ROOTS, exclude=ROUTE_LISTS)


def test_no_new_route_ships_without_a_test():
    assert _untested() - BASELINE_UNTESTED == set()


def test_baseline_has_no_route_that_is_now_tested_or_gone():
    assert BASELINE_UNTESTED - _untested() == set()

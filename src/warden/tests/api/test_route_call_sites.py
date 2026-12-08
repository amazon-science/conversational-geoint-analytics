"""Every Warden route has a test that calls it.

Pins the set of routes that no unit or integration test calls to a reviewed
baseline (see ``fangorn.heartwood.testing.route_call_sites`` for what counts as a call
site). A new route without a test fails here; so does a baseline entry that has
since gained one — delete it, the baseline only shrinks.
"""

from pathlib import Path

from fangorn.heartwood.testing import untested_routes
from fangorn.warden.api.main import create_app
from fangorn.warden.config import WardenConfig

REPO_ROOT = Path(__file__).resolve().parents[4]
TEST_ROOTS = [REPO_ROOT / "src/warden/tests", REPO_ROOT / "packages/tests/integration"]
#: Test files that name routes as data rather than call them.
ROUTE_LISTS = [
    Path(__file__),
    Path(__file__).with_name("test_mutating_routes_declare_a_scope.py"),
]

# Every optional router mounted, so the guard sees the whole route table.
_ALL_ROUTERS = WardenConfig(
    database_url="postgresql://localhost/test", test_seed_enabled=True
)

# Untested when this guard landed. Add a test and delete the entry; don't add
# entries for new routes.
BASELINE_UNTESTED = {
    ("PATCH", "/api/v1/verification/{verification_id}"),
    # No caller in the repo either — candidate for deletion.
    ("POST", "/api/v1/sessions/cleanup"),
}


def _untested() -> set[tuple[str, str]]:
    return untested_routes(create_app(_ALL_ROUTERS), TEST_ROOTS, exclude=ROUTE_LISTS)


def test_no_new_route_ships_without_a_test():
    assert _untested() - BASELINE_UNTESTED == set()


def test_baseline_has_no_route_that_is_now_tested_or_gone():
    assert BASELINE_UNTESTED - _untested() == set()

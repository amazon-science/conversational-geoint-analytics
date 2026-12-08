"""Unit tests for fangorn.heartwood.testing.route_introspection.

These helpers underpin every service's auth-perimeter guard, so a bug that made a
route *look* guarded when it isn't (or hid a route entirely) would let the
perimeter tests pass hollow. The load-bearing behaviors are verified directly:
nested-include prefix concatenation, and the two guard shapes that must both be
surfaced — a signature ``Depends`` (how the services guard routes today) and a
router-level ``include_router(dependencies=[...])`` guard (which lives in
FastAPI's lazy include context) — neither exercised by the per-service sentinels.
"""

from fastapi import APIRouter, Depends, FastAPI

from fangorn.heartwood.testing import (
    iter_api_routes,
    route_guard_dependencies,
    unscoped_mutating_routes,
)


def _guard() -> str:
    return "ok"


def _build_app() -> FastAPI:
    app = FastAPI()

    # Two-level nested include: the full path must concatenate BOTH prefixes.
    inner = APIRouter()

    @inner.get("/items")
    async def list_items() -> list:
        return []

    outer = APIRouter()
    outer.include_router(inner, prefix="/inner")
    app.include_router(outer, prefix="/api/v1")

    # Guard declared in the handler signature — the services' pattern (Warden's
    # ``_caller: str = Depends(get_current_user)``). Lands in the route's dependant.
    sig_guarded = APIRouter()

    @sig_guarded.get("/sig")
    async def sig(_caller: str = Depends(_guard)) -> dict:
        return {}

    app.include_router(sig_guarded, prefix="/sig-guarded")

    # Guard attached at include time — lives in the lazy include context, not the
    # route's dependant; iter_api_routes must thread it onto the route.
    router_guarded = APIRouter()

    @router_guarded.get("/rtr")
    async def rtr() -> dict:
        return {}

    app.include_router(
        router_guarded, prefix="/rtr-guarded", dependencies=[Depends(_guard)]
    )

    return app


def test_iter_api_routes_concatenates_nested_include_prefixes():
    paths = {path for _methods, path, _route in iter_api_routes(_build_app())}
    assert "/api/v1/inner/items" in paths


def test_route_guard_dependencies_surfaces_signature_guard():
    by_path = {path: route for _m, path, route in iter_api_routes(_build_app())}
    assert "_guard" in route_guard_dependencies(by_path["/sig-guarded/sig"])


def test_route_guard_dependencies_surfaces_router_level_guard():
    by_path = {path: route for _m, path, route in iter_api_routes(_build_app())}
    assert "_guard" in route_guard_dependencies(by_path["/rtr-guarded/rtr"])


def test_route_guard_dependencies_empty_for_unguarded_route():
    by_path = {path: route for _m, path, route in iter_api_routes(_build_app())}
    assert route_guard_dependencies(by_path["/api/v1/inner/items"]) == set()


def _scope_gate() -> None:
    return None


def test_unscoped_mutating_routes_names_each_ungated_change_and_nothing_else():
    """The three services' scope guards rest on this: a gated change, a read and
    a change gated at include time must not be reported; an ungated change must."""
    app = FastAPI()
    routes = APIRouter()

    @routes.get("/read")
    async def read() -> dict:
        return {}

    @routes.post("/open")
    async def open_change() -> dict:
        return {}

    @routes.delete("/gated", dependencies=[Depends(_scope_gate)])
    async def gated_change() -> dict:
        return {}

    app.include_router(routes, prefix="/api")
    included = APIRouter()

    @included.put("/at-include")
    async def included_change() -> dict:
        return {}

    app.include_router(included, prefix="/api", dependencies=[Depends(_scope_gate)])

    assert unscoped_mutating_routes(app, {"_scope_gate"}) == {("POST", "/api/open")}

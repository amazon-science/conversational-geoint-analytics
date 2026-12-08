"""Route-introspection helpers for auth-perimeter guard tests.

These walk a constructed FastAPI app to enumerate every registered route and the
auth dependencies guarding it. Each service's ``tests/api/test_auth_perimeter``
uses them to pin the set of endpoints reachable without authentication, so a new
unguarded route (or a new AuthMiddleware exclusion) cannot ship without a
deliberate, reviewed change to the expected set.

This deliberately reaches into FastAPI/Starlette internals: FastAPI uses lazy
router inclusion, so ``app.router.routes`` may hold ``_IncludedRouter``
placeholders rather than flattened ``APIRoute`` objects. Router-level guards
(``include_router(dependencies=[...])``) also live on those placeholders' include
context and are not merged into a child route's ``dependant`` until the router
materializes — so :func:`iter_api_routes` collects them while walking and
annotates each route, and :func:`route_guard_dependencies` surfaces them. Each
suite carries a sentinel test so a FastAPI upgrade that changes this shape fails
loudly instead of silently enumerating nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from fastapi import FastAPI
from fastapi.routing import APIRoute

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# iter_api_routes stashes the router-level guard names it accumulated down the
# include chain here, so route_guard_dependencies can surface them even though
# they are not reachable from the route object alone.
_ROUTER_GUARDS_ATTR = "_route_introspection_router_guards"


def _dependency_names(depends_list: list | None) -> frozenset[str]:
    """Names of the callables behind a list of ``Depends(...)`` markers."""
    names: set[str] = set()
    for dep in depends_list or []:
        call = getattr(dep, "dependency", None)
        if call is not None:
            names.add(getattr(call, "__name__", repr(call)))
    return frozenset(names)


def iter_api_routes(
    app: FastAPI,
) -> Iterator[tuple[frozenset[str], str, APIRoute]]:
    """Yield ``(http_methods, full_path, route)`` for every APIRoute in ``app``.

    Recurses into ``_IncludedRouter`` placeholders (FastAPI's lazy inclusion),
    prepending each include's prefix so ``full_path`` is the path a client hits,
    and accumulating router-level ``dependencies=[...]`` guards down the chain
    onto each route (read back by :func:`route_guard_dependencies`). Starlette
    ``Mount`` sub-apps (e.g. the MCP mounts) are not descended into — they
    self-guard and expose no ``APIRoute`` at this level.
    """

    def walk(
        routes: list, prefix: str, inherited: frozenset[str]
    ) -> Iterator[tuple[frozenset[str], str, APIRoute]]:
        for route in routes:
            if isinstance(route, APIRoute):
                setattr(route, _ROUTER_GUARDS_ATTR, inherited)
                yield frozenset(route.methods or ()), prefix + route.path, route
            elif type(route).__name__ == "_IncludedRouter":
                inner = getattr(route, "original_router", None)
                ctx = getattr(route, "include_context", None)
                inner_prefix = getattr(ctx, "prefix", "") or ""
                ctx_guards = _dependency_names(getattr(ctx, "dependencies", None))
                if inner is not None:
                    yield from walk(
                        inner.routes, prefix + inner_prefix, inherited | ctx_guards
                    )

    yield from walk(app.router.routes, "", frozenset())


def route_guard_dependencies(route: APIRoute) -> set[str]:
    """Return the names of every dependency callable guarding a route.

    Walks ``route.dependant`` transitively, so a path-operation guard declared in
    the handler signature (``_caller: str = Depends(get_current_user)`` — how the
    services guard their routes) or via the operation's own ``dependencies=[...]``
    is surfaced, plus the router-level guards ``iter_api_routes`` accumulated from
    the include chain (``include_router(dependencies=[...])``). Call this on routes
    yielded by :func:`iter_api_routes`; a route not seen by that walk carries no
    router-level annotation and only its own dependant tree is reported.
    """
    names: set[str] = set(getattr(route, _ROUTER_GUARDS_ATTR, frozenset()))
    stack = list(getattr(route.dependant, "dependencies", []) or [])
    while stack:
        dep = stack.pop()
        call = getattr(dep, "call", None)
        if call is not None:
            names.add(getattr(call, "__name__", repr(call)))
        stack.extend(getattr(dep, "dependencies", []) or [])
    return names


def unscoped_mutating_routes(
    app: FastAPI, gates: Iterable[str]
) -> set[tuple[str, str]]:
    """Return ``(METHOD, path)`` for each route that changes something ungated.

    A route changes something when it declares POST, PUT, PATCH or DELETE; it
    is gated when any dependency guarding it (see :func:`route_guard_dependencies`)
    is named in ``gates``, each service's set of scope checks.

    Args:
        app: The service's FastAPI app.
        gates: Names of the dependency callables that count as a scope gate.

    Returns:
        Every mutating ``(METHOD, path)`` with no gate.
    """
    gate_names = frozenset(gates)
    return {
        (method, path)
        for methods, path, route in iter_api_routes(app)
        if not route_guard_dependencies(route) & gate_names
        for method in methods & MUTATING_METHODS
    }

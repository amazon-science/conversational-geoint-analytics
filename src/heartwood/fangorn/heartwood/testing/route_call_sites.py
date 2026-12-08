"""Find API routes that no test calls.

Each service's ``tests/api/test_route_call_sites`` pins the set of routes with no
test call site to a reviewed baseline, so a new route cannot ship without at
least one test hitting it, and a baseline entry that gains a test must be
removed. This is a static search of test *source* — it proves a test names the
route with the right verb, not that the test is any good.

A call site is a string literal naming the route's path inside a call to the
route's verb (``client.post("/api/v1/user")``, ``http.get(f"{url}/user/{uid}")``,
``this.http.put(`/chat/${id}`)``). When the verb can't be read from the call
site (the path is assigned to a constant first), the match still counts, so
ambiguity never fails a build.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from fastapi import FastAPI

from fangorn.heartwood.testing.route_introspection import iter_api_routes

# FastAPI's own docs/spec endpoints are not service routes.
DOCS_PATHS = frozenset({"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"})
# Verbs FastAPI adds implicitly; a route is keyed by the verbs it declares.
IMPLICIT_METHODS = frozenset({"HEAD", "OPTIONS"})
HTTP_VERBS = ("get", "post", "put", "patch", "delete", "head", "options")
# Calls that make a request without naming the verb in the method name.
GENERIC_REQUEST_CALLS = ("request", "stream", "build_request")
SOURCE_SUFFIXES = (".py", ".ts", ".tsx")
SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", ".venv"})
# How far back from a path literal to look for the call that encloses it.
CALL_WINDOW = 300

_VERB_LITERAL = re.compile(r"[\"'](GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[\"']")
_CALL = re.compile(r"\.(\w+)\(")


def route_keys(app: FastAPI) -> set[tuple[str, str]]:
    """Return ``(METHOD, path)`` for each route; ``"*"`` for multi-verb routes.

    A route declaring several verbs (``api_route``, e.g. ext-authz) counts as
    called when any of them is, matching the auth-perimeter tests' ``"*"`` key.
    """
    keys: set[tuple[str, str]] = set()
    for methods, path, _route in iter_api_routes(app):
        if path in DOCS_PATHS:
            continue
        declared = methods - IMPLICIT_METHODS or methods
        method = next(iter(declared)) if len(declared) == 1 else "*"
        keys.add((method, path))
    return keys


def path_regex(path: str, prefix: str = "/api/v1") -> re.Pattern[str]:
    """Build a regex matching ``path`` as it appears in test source.

    Path parameters match a placeholder (``{ws_id}`` in an f-string, ``${id}``
    in a TS template literal) or a concrete segment; a parameter glued to a
    literal or using the ``path`` converter (``/ext-authz{path:path}``) is a
    catch-all. ``prefix`` is optional, because unit tests often mount a bare
    router — but without it the path must start a string or follow an f-string
    field, so ``/user`` doesn't match inside ``/api/v1/users``.
    """
    stripped = path.removeprefix(prefix) if prefix else path
    parts = re.split(r"(\{[^}]+\})", stripped)
    pattern = ""
    for i, part in enumerate(parts):
        if not part.startswith("{"):
            pattern += re.escape(part)
        elif part.endswith(":path}") or (
            i > 0 and parts[i - 1] and not parts[i - 1].endswith("/")
        ):
            pattern += r"[^\"'`\s]*"
        else:
            pattern += r"(?:\$?\{[^}]+\}|[^/\"'`\s?{}$]+)"
    if prefix and path.startswith(prefix):
        body = rf"(?:{re.escape(prefix)}{pattern}|(?<=[\"'`}}]){pattern})"
    else:
        body = pattern
    return re.compile(body + r"(?=/?[\"'`?#]|$)", re.MULTILINE)


def call_verb(text: str, start: int) -> str | None:
    """Return the HTTP verb of the call enclosing the match at ``start``.

    Takes the nearest ``.verb(`` call before the match; for a generic
    ``.request(`` / ``.stream(`` call, the quoted verb that follows it. ``None``
    when no call is visible.
    """
    window_start = max(0, start - CALL_WINDOW)
    calls = list(_CALL.finditer(text, window_start, start))
    if not calls:
        return None
    name = calls[-1].group(1).lower()
    if name in HTTP_VERBS:
        return name.upper()
    if name in GENERIC_REQUEST_CALLS:
        verb = _VERB_LITERAL.search(text, calls[-1].end(), start + 200)
        return verb.group(1) if verb else None
    return None


def is_called(
    method: str, path: str, sources: Iterable[str], prefix: str = "/api/v1"
) -> bool:
    """True if any source calls ``method path`` (or names it with no visible verb)."""
    regex = path_regex(path, prefix)
    for text in sources:
        for match in regex.finditer(text):
            verb = call_verb(text, match.start())
            if verb is None or method == "*" or verb == method:
                return True
    return False


def read_sources(roots: Iterable[Path], exclude: Iterable[Path] = ()) -> list[str]:
    """Read every Python/TypeScript source file under ``roots``, minus ``exclude``."""
    skipped = {path.resolve() for path in exclude}
    texts: list[str] = []
    for root in roots:
        for file in sorted(root.rglob("*")):
            if file.suffix not in SOURCE_SUFFIXES or SKIPPED_DIRS & set(file.parts):
                continue
            if file.resolve() not in skipped:
                texts.append(file.read_text(errors="ignore"))
    return texts


def untested_routes(
    app: FastAPI,
    test_roots: Iterable[Path],
    *,
    exclude: Iterable[Path] = (),
    prefix: str = "/api/v1",
) -> set[tuple[str, str]]:
    """Return the routes of ``app`` that no file under ``test_roots`` calls.

    Args:
        app: The service's constructed FastAPI app.
        test_roots: Directories of test source to search — typically the
            service's unit tests and ``packages/tests/integration``.
        exclude: Files to leave out — the calling guard, whose baseline names
            the very paths it is checking.
        prefix: The service's API prefix, optional at call sites.

    Returns:
        ``(METHOD, path)`` keys, as produced by :func:`route_keys`.
    """
    sources = read_sources(test_roots, exclude)
    return {
        (method, path)
        for method, path in route_keys(app)
        if not is_called(method, path, sources, prefix)
    }

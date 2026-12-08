"""Shared machinery for introspectable SDK namespaces (``data.sources``,
``capabilities``).

Both surfaces expose a set of named handles the agent discovers by
introspection rather than keyword search: ``dir(ns)`` lists every handle,
``ns.<name>`` resolves one *tolerantly*, and an unknown name self-heals with
candidates instead of dead-ending. The resolution ladder and self-heal are
identical across the surfaces (only the noun and the handle type differ), so
they live here once — two copies of a non-trivial matcher would silently drift.

Resolution ladder (``_resolve``), each tier skipped if it is *ambiguous*
(matches more than one handle) so a guess never resolves to the wrong thing:

1. exact slug (``usgs_seismic_data``);
2. the requested name as a UNIQUE slug substring (``seismic`` → …);
3. the requested word as a UNIQUE whole-token match against a handle's own
   metadata — slug/title/description, singular-folded on both sides
   (``earthquake`` → the source that *describes itself* that way, even though
   the word never appears in the slug). Generalizes to any handle with a real
   description; no per-item knowledge is baked into the SDK.

A subclass supplies ``_build_handles()`` and the human-facing ``_noun`` /
messages; each handle it builds must expose a ``_match_tokens`` frozenset
(build it with :func:`build_match_tokens`).
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.heartwood.models import (
    HealthStatus,
    PaginatedResponse,
    ServerRegistration,
    ToolSearchResult,
)

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_NON_IDENT = re.compile(r"[^a-z0-9]+")
_TRAILING_VERSION = re.compile(r"_?v\d+$")
# Word tokens for metadata matching — alphabetic runs, so "mag >= 4" and version
# markers don't pollute the token set.
_WORD = re.compile(r"[a-z]+")


def server_status_note(server: Any) -> str | None:
    """A short flag for a tool whose server is not answering, else ``None``.

    Tools of an unhealthy server stay listed (the server may recover) but are
    marked, so the agent does not treat a call that is bound to fail as normal.
    """
    status = getattr(server, "health_status", None)
    if status == HealthStatus.UNREACHABLE:
        return "server unreachable"
    if status == HealthStatus.DEGRADED:
        return "server degraded"
    return None


def describe_unavailable_server(server: ServerRegistration) -> str:
    """One line saying a server is registered but not answering, and why."""
    since = (
        f"last answered {server.last_seen:%Y-%m-%d %H:%M} UTC"
        if server.last_seen
        else "never answered since registration"
    )
    error = f"; last error: {server.last_error}" if server.last_error else ""
    return f"{server.id}: registered, currently unreachable ({since}{error})"


class HandleList(list):
    """Search hits that remember whether the search was capped.

    A plain list in every other respect. ``has_more`` tells the agent
    "top N" from "all"; ``repr`` says so too, since an agent that prints the
    result is otherwise shown a list that looks complete.
    """

    def __init__(
        self,
        handles: list[Any],
        *,
        has_more: bool = False,
    ) -> None:
        super().__init__(handles)
        self.has_more = has_more

    def truncation_note(self) -> str:
        """The "showing N; more available" line, or ``""`` when all fit."""
        if not self.has_more:
            return ""
        return f"showing {len(self)}; more available — narrow the query or raise limit"

    def __repr__(self) -> str:
        note = self.truncation_note()
        base = super().__repr__()
        return f"{base}  # {note}" if note else base


def _singular(word: str) -> str:
    """Fold a trailing plural ``s`` so ``earthquakes`` matches ``earthquake``.

    Deliberately naive (one trailing ``s``, length-guarded) — this is a
    forgiving-match aid, not a linguistics engine. ``seismic`` is left alone
    (stripping to ``seismi`` would help nothing), ``buses`` is out of scope.
    """
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _slugify_source(tool_name: str, *, strip_trailing_version: bool = True) -> str:
    """Derive a stable snake_case attribute name from an MCP tool name.

    ``USGSSeismicDatav1`` → ``usgs_seismic_data``. The slug is what the agent
    sees in ``dir(...)`` and types as ``<namespace>.<slug>``; it must be a valid
    identifier, stable across sessions, and greppable. The original qualified
    name is preserved on the handle for invocation, so the slug is purely an
    ergonomic surface. Callers that use a trailing version as part of their
    published identity keep it with ``strip_trailing_version=False``.
    """
    spaced = _CAMEL_BOUNDARY.sub("_", tool_name)
    slug = _NON_IDENT.sub("_", spaced.lower()).strip("_")
    if strip_trailing_version:
        # Registry versions are bookkeeping, not something a source caller
        # should have to type or guess.
        slug = _TRAILING_VERSION.sub("", slug)
    return slug or tool_name.lower()


def build_match_tokens(slug: str, title: str, description: str) -> frozenset[str]:
    """The handle's own vocabulary for forgiving name resolution.

    Built from the words the handle describes ITSELF with (slug + title + the
    FULL description, not just a one-liner) so a first guess like "earthquake"
    lands on the handle whose description says "earthquake" — knowledge that
    lives with the connector, not hardcoded in this SDK. Singular-folded so
    plural/singular guesses share a token.
    """
    haystack = f"{slug} {title} {description}".lower()
    return frozenset(_singular(w) for w in _WORD.findall(haystack))


class ResolvingNamespace(SandboxNamespace):
    """A namespace of introspectable handles resolved tolerantly by name.

    Owns the exact→substring→metadata resolution ladder, the ``__getattr__``
    self-heal, lazy one-shot enumeration, and the enumerate→slugify→build loop
    (including slug-collision disambiguation). Subclasses set ``_noun``, supply
    ``_enumerate()`` (which invoker call lists their tools) and ``_make_handle()``
    (which handle class to build — each handle exposing ``_match_tokens``), and
    may override ``__dir__`` / ``_availability_hint`` / ``__repr__``.
    """

    _noun: str = "item"
    # The server tool_group this namespace enumerates; names its unreachable
    # servers. None for a namespace with no such group.
    _tool_group: str | None = None
    # True for a set that can grow while a turn runs: dir() lists afresh, and a
    # name the cached list lacks may be new, so a miss lists again once before
    # it fails.
    _reload_on_miss: bool = False
    # Source registries append a bookkeeping version marker. Capability version
    # suffixes identify separately published tools and must remain callable.
    _strip_trailing_version: bool = True

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker
        # slug -> handle, built lazily on first access. None until loaded.
        self._handles: dict[str, Any] | None = None
        # Fetched with the handles and dropped with them, so repr() in a loop
        # costs no extra call.
        self._unavailable: list[ServerRegistration] | None = None

    def _ensure_loaded(self) -> dict[str, Any]:
        if self._handles is None:
            self._handles = self._build_handles()
        return self._handles

    def _enumerate(self) -> list[ToolSearchResult]:
        """List the tools this namespace exposes (e.g. ``invoker.list_sources()``)."""
        raise NotImplementedError

    def _make_handle(self, slug: str, tool: Any, server_note: str | None = None) -> Any:
        """Build one handle for a tool, keyed by its derived ``slug``.

        ``server_note`` flags a tool whose server is not answering.
        """
        raise NotImplementedError

    def _search_page(
        self, query: str, *, limit: int
    ) -> PaginatedResponse[ToolSearchResult]:
        """Ranked search over this namespace's tool_group (backs ``search``).

        Semantic when embeddings are on, lexical otherwise. A namespace with no
        invoker or tool group has an empty ``search`` rather than erroring.
        """
        if self._invoker is not None and self._tool_group is not None:
            return self._invoker.search_group_page(query, self._tool_group, limit=limit)
        return PaginatedResponse[ToolSearchResult]()

    def _unavailable_servers(self) -> list[ServerRegistration]:
        """Registered servers of this namespace's group that are not answering."""
        if self._invoker is None or self._tool_group is None:
            return []
        if self._unavailable is None:
            self._unavailable = self._invoker.list_unavailable_servers(self._tool_group)
        return self._unavailable

    def unavailable(self) -> list[str]:
        """Servers that are registered but not answering, one line each.

        A server that failed to introspect has no entries in ``dir(...)``; that
        is not the same as the source not existing. Each line gives the server,
        when it last answered, and its last error where one was recorded.
        Empty when every registered server is answering.
        """
        return [describe_unavailable_server(s) for s in self._unavailable_servers()]

    def _slugify_tool_name(self, tool_name: str) -> str:
        """Return the namespace's stable handle name for one MCP tool."""
        return _slugify_source(
            tool_name, strip_trailing_version=self._strip_trailing_version
        )

    def _build_handles(self) -> dict[str, Any]:
        # A bare (None) invoker means signature-only introspection (the
        # always-on prompt catalogue builds top-level namespaces this way) —
        # nothing to enumerate, so return empty rather than call through it.
        if self._invoker is None:
            return {}
        handles: dict[str, Any] = {}
        for r in self._enumerate():
            tool = r.tool
            slug = self._slugify_tool_name(tool.name)
            # On the rare slug collision, disambiguate with the server id so
            # both handles stay reachable rather than one shadowing the other.
            if slug in handles:
                slug = f"{slug}_{self._slugify_tool_name(tool.server_id)}"
            handles[slug] = self._make_handle(
                slug, tool, server_note=server_status_note(r.server)
            )
        return handles

    def _resolve(self, name: str) -> str | None:
        """Map a requested name to a real slug, tolerantly but deterministically.

        See the module docstring for the exact→substring→metadata ladder.
        Ambiguous or absent → ``None``, and ``__getattr__`` self-heals by naming
        the candidates.
        """
        handles = self._ensure_loaded()
        if name in handles:
            return name

        want = name.lower()
        # Tier 2: unique slug substring.
        slug_hits = [s for s in handles if want in s]
        if len(slug_hits) == 1:
            return slug_hits[0]

        # Tier 3: unique whole-token match against each handle's own metadata.
        token = _singular(want)
        meta_hits = [s for s, h in handles.items() if token in h._match_tokens]
        if len(meta_hits) == 1:
            return meta_hits[0]
        return None

    def search(self, query: str, *, limit: int = 10) -> HandleList:
        """Ranked search for handles matching ``query`` — the fallback to ``dir``.

        ``dir(ns)`` + ``ns.<name>`` is the primary, complete, deterministic
        surface; it leans on the agent to bridge vocabulary (scan the names,
        pick ``usgs_seismic_data`` for "earthquake"). ``search`` is the escape
        hatch for when that bridge is hard at scale: it runs a RANKED query
        (semantic when tool embeddings are enabled, lexical otherwise) and hands
        back the matching handles — the SAME callable, introspectable handles
        ``dir`` exposes, ordered by relevance — never opaque strings to retype.
        So ``data.sources.search("earthquake")`` finds a source described only
        as "seismic", then ``search(...)[0](where=...)`` fetches it.

        Prefer ``dir``/``groups`` first (complete, no ranking to mis-order);
        reach for ``search`` when you have a concept but not the name.

        Args:
            query: Natural-language or keyword description of what you want.
            limit: Maximum ranked handles to return.

        Returns:
            Handles whose tool matched, best first. Empty when nothing matched
            (and, when a name is what you have, ``dir(...)`` still lists all).
            ``has_more`` is True when further matches were left out by ``limit``
            — narrow the query or raise ``limit``.
        """
        handles = self._ensure_loaded()
        # Map ranked hits back onto the cached handles so search() returns the
        # exact objects dir()/resolution expose (identity + introspection
        # intact). A hit not in the cache (edge: registered mid-session, after
        # enumeration) is built on the fly so the result is still a live handle.
        found: list[Any] = []
        seen: set[str] = set()
        page = self._search_page(query, limit=limit)
        for r in page.items:
            slug = self._slugify_tool_name(r.tool.name)
            if slug in seen:
                continue
            seen.add(slug)
            found.append(
                handles.get(slug)
                or self._make_handle(
                    slug, r.tool, server_note=server_status_note(r.server)
                )
            )
        return HandleList(found, has_more=page.has_more)

    def __dir__(self) -> list[str]:
        # The whole point: dir(ns) lists every handle name so the agent reads
        # and filters the real set instead of guessing a keyword. ``search`` is
        # surfaced alongside so the ranked-search fallback is discoverable the
        # same way (it never shadows a handle — resolution checks handles first).
        if self._reload_on_miss:
            self._handles = None
            self._unavailable = None
        return sorted([*self._ensure_loaded(), "search", "unavailable"])

    def __getattr__(self, name: str) -> Any:
        # __getattr__ runs only when normal attribute lookup fails, so this is
        # the path for ns.<handle>. Private/dunder names are never handles —
        # let them raise normally (also avoids recursion on _handles).
        if name.startswith("_"):
            raise AttributeError(name)
        slug, handles = self._lookup(name)
        if slug is not None:
            return handles[slug]
        raise AttributeError(self._not_found_message(name, handles))

    def __getitem__(self, name: str) -> Any:
        # Subscript access ``ns[name]`` for the case attribute access can't
        # serve: a name held in a VARIABLE, so a loop can survey many handles in
        # one cell — ``for n in names: ns[n](...)`` — the mini-script shape the
        # prompt teaches. Same tolerant ``_resolve`` ladder as ``__getattr__``;
        # a miss raises ``KeyError`` (subscript's idiom) carrying the same
        # candidate suggestions, so a bad name self-heals identically.
        slug, handles = self._lookup(name)
        if slug is not None:
            return handles[slug]
        raise KeyError(self._not_found_message(name, handles))

    def _lookup(self, name: str) -> tuple[str | None, dict[str, Any]]:
        """Resolve ``name``, listing again once on a miss if the set can grow.

        Returns:
            The resolved slug, or None, and the handles it was resolved against.
        """
        slug = self._resolve(name)
        if slug is None and self._reload_on_miss:
            self._handles = None
            self._unavailable = None
            slug = self._resolve(name)
        return slug, self._ensure_loaded()

    def _suggestions(self, name: str, handles: dict[str, Any]) -> list[str]:
        """Closest real handles for a failed lookup — metadata first, then typos.

        Two complementary signals: handles that describe themselves with this
        word (the ambiguous-vocabulary case — ``_resolve`` declined because more
        than one matched; name them all) and lexical near-misses on the slug
        (typos). Metadata matches come first — they're the stronger signal.
        """
        token = _singular(name.lower())
        by_metadata = sorted(s for s, h in handles.items() if token in h._match_tokens)
        close = difflib.get_close_matches(name, sorted(handles), n=5, cutoff=0.4)
        return by_metadata + [s for s in close if s not in by_metadata]

    def _not_found_message(self, name: str, handles: dict[str, Any]) -> str:
        msg = f"No {self._noun} '{name}'."
        suggestions = self._suggestions(name, handles)
        if suggestions:
            msg += f" Did you mean: {', '.join(suggestions[:5])}?"
        unavailable = self.unavailable()
        if unavailable:
            msg += (
                " Registered but not answering right now — it may be one of "
                "these, not absent: " + "; ".join(unavailable) + "."
            )
        return msg + self._availability_hint(handles)

    def _availability_hint(self, handles: dict[str, Any]) -> str:
        """Trailing "N available — list them with dir(...)" guidance. Override
        to name the concrete namespace / handle empty and non-empty cases."""
        return ""

"""SDK namespace registry — single source of truth for available namespaces.

Maps scope names to SDK namespace classes, so namespace availability is defined
in one place.

``notes`` is special: it needs a shared board plus an author role, not just the
invoker, so its owner wires it rather than the bare registry. Everything else
comes from ``build_scoped_namespaces``.
"""

import inspect
from functools import lru_cache
from typing import Any

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.infrastructure.sandbox.sdk.alerts import AlertsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.analytics import AnalyticsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.artifacts import ArtifactsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.automl import AutomlNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.builds import BuildsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.capabilities import (
    CapabilitiesNamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.data import DataNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.documents import DocumentsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.geo import GeoNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import MLNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.notes import NotesBoard, NotesNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.scripts import ScriptsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.spatial import SpatialNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.tools import ToolsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import UINamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace import WorkspaceNamespace

NAMESPACE_REGISTRY: dict[str, type] = {
    "alerts": AlertsNamespace,
    "analytics": AnalyticsNamespace,
    "artifacts": ArtifactsNamespace,
    "automl": AutomlNamespace,
    "builds": BuildsNamespace,
    "capabilities": CapabilitiesNamespace,
    "data": DataNamespace,
    "documents": DocumentsNamespace,
    "geo": GeoNamespace,
    "ml": MLNamespace,
    "scripts": ScriptsNamespace,
    "spatial": SpatialNamespace,
    "tools": ToolsNamespace,
    "ui": UINamespace,
    "workspace": WorkspaceNamespace,
}

# Scope name for the shared research scratchpad. Not in NAMESPACE_REGISTRY
NOTES_SCOPE = "notes"

ALL_SCOPES: frozenset[str] = frozenset({*NAMESPACE_REGISTRY, NOTES_SCOPE})

# SDK methods the agent is offered only when the submitting client declared the
# capability that serves them (``ExecutionRequest.client_capabilities``). Without
# it the method is left out of the SDK reference and ``help()``, so the agent
# never plans around a call that can only fail. The method itself still raises a
# clear error if called anyway.
CAPABILITY_GATED_METHODS: dict[ClientCapability, frozenset[str]] = {
    ClientCapability.MAP_SNAPSHOT: frozenset({"ui.snapshot"}),
    ClientCapability.MAP_STATE: frozenset({"ui.state"}),
}

# Withheld from the sandbox when ``mlops_enabled`` is false.
MLOPS_SCOPES: frozenset[str] = frozenset({"ml", "automl", "builds"})


# Default per-method budget for the always-on catalogue. The value is a config
# field (``ENTMOOT_SANDBOX_CATALOG_DESCRIPTION_MAX_CHARS``) because it is paid in
# the system prompt on every model call; this reads its default rather than
# restating the number, so the two cannot drift.
_DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS: int = EntmootConfig.model_fields[
    "sandbox_catalog_description_max_chars"
].default


def build_scoped_namespaces(
    scopes: list[str],
    invoker: SDKToolInvoker,
    *,
    notes_board: NotesBoard | None = None,
    notes_author: str = "agent",
    alert_script_id: str | None = None,
    alert_execution_id: str | None = None,
) -> dict[str, Any]:
    """Build SDK namespace objects for the requested scopes.

    Only namespaces listed in ``scopes`` are instantiated, so the caller
    controls what SDK capabilities each agent receives.

    Args:
        scopes: List of namespace names (e.g., ["ml", "analytics"]).
        invoker: SDK tool invoker for MCP tool calls.
        notes_board: Shared board backing the ``notes`` scope — the one board a
            lead and its workers both write to; required if ``"notes"`` is in
            ``scopes``.
        notes_author: Role to attribute this agent's notes to (e.g. ``"lead"``
            or a worker's role).
        alert_script_id: The running script's id, bound into the ``alerts``
            scope so ``alerts.alarm(...)`` records against it without the agent
            typing an id. ``None`` (interactive/authoring run, or the describe
            pass) makes declarations previews that persist nothing.
        alert_execution_id: The run's execution id, bound into ``alerts`` so a
            declaration links to the run whose lineage explains it.

    Returns:
        Dict mapping namespace names to instantiated namespace objects.

    Raises:
        ValueError: If a requested scope is not in the registry, or if
            ``"notes"`` is requested without a ``notes_board``.
    """
    namespaces: dict[str, Any] = {}
    for scope in scopes:
        if scope == NOTES_SCOPE:
            if notes_board is None:
                raise ValueError(
                    "The 'notes' scope requires a notes_board (the "
                    "conversation's shared research board); none was provided."
                )
            namespaces[scope] = NotesNamespace(notes_board, notes_author)
            continue
        cls = NAMESPACE_REGISTRY.get(scope)
        if cls is None:
            # A stored scope set is only valid for the SDK version it was authored
            # against (``provenance.sdk_version``). Reconciling a stale one is
            # unsolved, so a scope this registry no longer knows fails the run.
            raise ValueError(
                f"Unknown SDK namespace '{scope}'. Available: {sorted(ALL_SCOPES)}"
            )
        if scope == "alerts":
            namespaces[scope] = cls(
                invoker,
                script_id=alert_script_id,
                execution_id=alert_execution_id,
            )
        else:
            namespaces[scope] = cls(invoker)
    return namespaces


def unavailable_sdk_methods(
    capabilities: frozenset[ClientCapability] | set[ClientCapability] | list[Any],
) -> frozenset[str]:
    """Qualified SDK methods the client's capabilities do not unlock.

    Args:
        capabilities: What the submitting client declared it can answer.

    Returns:
        Names like ``"ui.snapshot"`` to leave out of the SDK reference.
    """
    declared = set(capabilities)
    return frozenset(
        method
        for capability, methods in CAPABILITY_GATED_METHODS.items()
        if capability not in declared
        for method in methods
    )


def describe_namespaces(
    namespaces: dict[str, Any],
    description_max_chars: int = _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
    omit: frozenset[str] = frozenset(),
) -> str:
    """Generate an SDK reference from live namespace objects.

    Introspects each namespace's public methods — extracting names,
    signatures, and docstrings — to produce the reference block injected
    into prompts via {{ sdk_reference }}.

    The reference is rendered as a PYTHON CODE BLOCK, not a signature list: each
    namespace gets a ``# <name> — …`` header comment and each method reads as
    callable code — ``name.method(sig)   # one-line doc`` —
    with any longer docstring following as indented ``#`` comments. This is
    deliberate: the model's strong prior is "documented methods laid out like
    a catalogue = tools you invoke", which drove agents to import the namespaces
    or call them as top-level tools. Code-shaped text reads as "Python I write
    inside execute_python", which is exactly what these are.

    Only genuine :class:`SandboxNamespace` instances are described. Other
    entries injected into the sandbox alongside them (e.g. the ``help``
    callable) are not namespaces and must not appear in the catalogue —
    describing a bare function emits a bogus line that misleads the model.

    ``omit`` lists qualified methods (``"ui.snapshot"``) to leave out, see
    :func:`unavailable_sdk_methods`.
    """
    sections: list[str] = []
    for name, ns in namespaces.items():
        if not isinstance(ns, SandboxNamespace):
            continue
        methods = _describe_namespace(name, ns, description_max_chars, omit)
        if methods:
            # Header comment framing the block as in-scope Python, not tools.
            header = (
                f"# {name} — SDK object already in scope; "
                f"call inside execute_python (do not import, not a tool):"
            )
            sections.append(f"{header}\n{methods}")
    return "\n\n".join(sections)


@lru_cache(maxsize=None)
def describe_scoped_catalog(
    scopes: frozenset[str],
    description_max_chars: int = _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
    capabilities: frozenset[ClientCapability] = frozenset(),
) -> str:
    """SDK reference for a scope set, built from a BARE (invoker-less) catalogue.

    The SDK reference is only method signatures + docstrings, so it needs no
    live invoker — and building it from a bare namespace set is what keeps it
    safe to call from ANY thread, including the event-loop thread. Building it
    from *live* namespaces instead would trip ``dir()`` on the introspectable
    ``data.sources`` / ``capabilities`` namespaces, which forces a synchronous
    gateway enumerate through the invoker bridge; done on the loop thread (e.g.
    while assembling a spawned worker's prompt) that self-deadlocks for the full
    bridge timeout. So both the lead prompt and spawned-worker prompts describe
    the SDK this way — signatures only, no enumeration.

    ``notes`` is described too when in scope, even though it isn't in
    NAMESPACE_REGISTRY (it needs a shared board at runtime): description only
    introspects method signatures, never calls them, so a board-less
    ``NotesNamespace(None, ...)`` renders the same reference. Omitting it would
    silently drop notes.* from the prompt of every agent that carries the scope.

    ``capabilities`` are what the submitting client declared it can answer.
    Methods gated on a capability it lacks (``CAPABILITY_GATED_METHODS``) are
    left out, so the default (none) suits every caller with no browser behind
    it: spawned workers, skill references, scripts.

    Cached per (scopes, capabilities): the output depends solely on those,
    identical across turns/workers, so the ``inspect`` pass runs once.
    """
    registry_scopes = [s for s in scopes if s in NAMESPACE_REGISTRY]
    if not registry_scopes and NOTES_SCOPE not in scopes:
        return ""
    # invoker=None → namespaces describe their own methods but can't enumerate.
    namespaces: dict[str, Any] = build_scoped_namespaces(
        sorted(registry_scopes),
        invoker=None,  # type: ignore[arg-type]
    )
    if NOTES_SCOPE in scopes:
        # Board-less: safe because description never invokes the methods.
        namespaces[NOTES_SCOPE] = NotesNamespace(None, "agent")  # type: ignore[arg-type]
    return describe_namespaces(
        namespaces, description_max_chars, unavailable_sdk_methods(capabilities)
    )


def _describe_namespace(
    name: str,
    ns: object,
    description_max_chars: int = _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
    omit: frozenset[str] = frozenset(),
) -> str:
    """Describe a single namespace's public methods as Python-code lines."""
    lines: list[str] = []
    if hasattr(ns, "__call__") and not isinstance(ns, type):
        call_method = getattr(ns, "__call__")
        if hasattr(call_method, "__func__"):
            call_method = call_method.__func__
        lines.extend(_render_method(name, call_method, description_max_chars))
    for attr_name in sorted(dir(ns)):
        if attr_name.startswith("_") or f"{name}.{attr_name}" in omit:
            continue
        attr = getattr(ns, attr_name, None)
        if attr is None:
            continue
        # A public attribute that is itself an introspectable namespace (e.g.
        # ``data.sources``) exposes discovery methods (``search``/``groups``)
        # the agent must see — otherwise the only *rendered* generic reach is
        # ``tools.call`` and workers fall back to spamming it (the catalog-removal
        # regression). Render those nested methods from the CLASS, never the
        # instance: ``dir()``/enumeration on a live ``SourcesNamespace`` bridges
        # to the gateway and self-deadlocks on the loop thread (see
        # ``describe_scoped_catalog``), whereas ``inspect.getmembers(type(attr))``
        # is a pure, safe class introspection.
        if isinstance(attr, SandboxNamespace):
            lines.extend(
                _describe_nested_namespace(
                    f"{name}.{attr_name}", attr, description_max_chars
                )
            )
            continue
        if not callable(attr):
            continue
        lines.extend(_render_method(f"{name}.{attr_name}", attr, description_max_chars))
    return "\n".join(lines)


def _describe_nested_namespace(
    qualified: str,
    ns: object,
    description_max_chars: int = _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
) -> list[str]:
    """Render a nested namespace's public methods from its CLASS (deadlock-safe).

    Used for introspectable sub-namespaces like ``data.sources`` whose methods
    (``search``/``groups``) would otherwise never appear in the static SDK
    reference — only via a live ``dir()``, which enumerates through the gateway
    and cannot run on the loop thread. Introspecting ``type(ns)`` sidesteps the
    instance ``__dir__`` entirely, so no enumeration is triggered.
    """
    lines: list[str] = []
    for attr_name, func in inspect.getmembers(type(ns), predicate=inspect.isfunction):
        if attr_name.startswith("_"):
            continue
        lines.extend(
            _render_method(f"{qualified}.{attr_name}", func, description_max_chars)
        )
    return lines


def _render_method(
    qualified: str,
    func: object,
    description_max_chars: int = _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
) -> list[str]:
    """Render one method as Python-code reference lines.

    Produces ``qualified(params)   # <first doc line>`` followed by any
    remaining docstring lead lines as indented ``#`` comments — so the whole
    reference reads as callable code with comments, not a tool catalogue. The
    doc text itself is unchanged (multi-line docstrings survive); only its
    presentation shifts from ``→ …`` / bare-indent to code comments.
    """
    sig = inspect.signature(func)
    params = _format_params(sig)
    desc = _extract_description(func, description_max_chars)
    call = f"  {qualified}({params})"
    if not desc:
        return [call]
    doc_lines = desc.splitlines()
    out = [f"{call}   # {doc_lines[0]}"]
    out.extend(f"    # {line}" for line in doc_lines[1:])
    return out


def _format_params(sig: inspect.Signature) -> str:
    """Format signature parameters, excluding 'self'.

    ``from __future__ import annotations`` stringizes annotations, so a param
    renders as ``dataset: "'str | WorkspaceRef'"`` — the type is a quoted string
    literal. Strip that redundant quoting so the agent reads a clean
    ``dataset: str | WorkspaceRef``.
    """
    parts: list[str] = []
    saw_keyword_only = False
    for name, p in sig.parameters.items():
        if name == "self":
            continue
        if p.kind == inspect.Parameter.VAR_POSITIONAL:
            parts.append(f"*{name}")
            saw_keyword_only = True
        elif p.kind == inspect.Parameter.VAR_KEYWORD:
            parts.append(f"**{name}")
        elif p.kind == inspect.Parameter.KEYWORD_ONLY and not saw_keyword_only:
            parts.append("*")
            parts.append(_clean_param(p))
            saw_keyword_only = True
        else:
            parts.append(_clean_param(p))
    return ", ".join(parts)


def _clean_param(p: inspect.Parameter) -> str:
    """Render a parameter, unquoting a stringized annotation for readability."""
    rendered = str(p)
    if p.annotation is inspect.Parameter.empty or not isinstance(p.annotation, str):
        return rendered
    # str(p) renders the string annotation with surrounding repr quotes, e.g.
    # ``dataset: 'str | X'``. Replace that first occurrence with the bare type.
    quoted = repr(p.annotation)
    return rendered.replace(quoted, p.annotation, 1)


# The blank line between two rendered paragraphs, counted toward the budget.
_PARAGRAPH_SEPARATOR_LENGTH = 2


def _rendered_length(paragraph: list[str]) -> int:
    """Characters a paragraph contributes once its lines are rejoined."""
    return sum(len(line) for line in paragraph) + len(paragraph) - 1


def _rejoin(paragraphs: list[list[str]]) -> str:
    """Render paragraphs, keeping the blank line between them.

    Structure is load-bearing for a verb whose description states a multi-part
    contract; flattening it into one block is what makes such a description
    unreadable in the prompt.
    """
    return "\n\n".join("\n".join(paragraph) for paragraph in paragraphs)


def _extract_description(
    func: object,
    description_max_chars: int = _DEFAULT_CATALOG_DESCRIPTION_MAX_CHARS,
) -> str:
    """Extract a budgeted description from a docstring.

    Returns the summary paragraph plus as many following paragraphs as fit in
    ``description_max_chars``, stopping on a paragraph boundary so
    the text never ends mid-sentence; the summary paragraph is always kept. A
    verb decorated with :func:`catalog_full` opts out of the budget and is
    returned whole. Everything from ``Args:`` onward is excluded.
    """
    doc = inspect.getdoc(func)
    if not doc:
        return ""
    paragraphs: list[list[str]] = []
    current: list[str] = []
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped in ("Args:", "Returns:", "Raises:", "Note:", "Notes:"):
            break
        if not stripped:
            if current:
                paragraphs.append(current)
                current = []
            continue
        current.append(stripped)
    if current:
        paragraphs.append(current)
    if not paragraphs:
        return ""
    if getattr(func, "_catalog_full", False):
        return _rejoin(paragraphs)
    kept = [paragraphs[0]]
    size = _rendered_length(paragraphs[0])
    for paragraph in paragraphs[1:]:
        extra = _PARAGRAPH_SEPARATOR_LENGTH + _rendered_length(paragraph)
        if size + extra > description_max_chars:
            break
        kept.append(paragraph)
        size += extra
    return _rejoin(kept)

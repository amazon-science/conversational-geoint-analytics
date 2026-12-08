"""SDK ``capabilities`` — registered ML capabilities as introspectable objects.

An ML capability (a trained model deployed behind a KServe endpoint) is
registered as a tool on the ``capabilities`` server. These tools are created
*dynamically* at registration time, so a code-native agent cannot know their
names ahead of time — and they have no first-class SDK method the way data
fetches (``data.sources``), SQL (``analytics``), or artifacts
(``artifacts.write``) do. Without a way to *enumerate* them the agent is
left to guess a plausible
name (``weather_predict``, ``predict_weather``, …) and invent a tool that does
not exist.

This closes that gap with the same shape as ``data.sources``: capabilities are
live objects in scope. ``dir(capabilities)`` lists every capability the session
is authorized for; ``help(capabilities.weather_classifier)`` shows its input
fields; ``capabilities.weather_classifier(temperature=22.1, humidity=45)``
invokes it and returns the prediction. Discovery is by introspection over the
real set, not a keyword search — no guessing, no hallucinated names.

The set is enumerated on first use (deterministic, unranked — via
``enumerate_tools(tool_group="capabilities")``, never the search machinery) and
cached. ``dir(capabilities)`` lists afresh, and a name the cache lacks is looked
up once more against a fresh list, so a capability a build registers mid-turn
shows up and resolves. Unknown-name access
self-heals by matching the requested word against
each capability's own name/title/description plus a close-match hint, so a first
guess resolves rather than dead-ends.
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    _CAPABILITY_TOOL_GROUP,
    SDKToolInvoker,
    _first_line,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.resolving import (
    ResolvingNamespace,
    build_match_tokens,
)
from fangorn.heartwood.models import ToolSearchResult


class CapabilityHandle:
    """One ML capability, as a callable that invokes it.

    Calling the handle invokes the capability's deployed model with the given
    fields and returns the result (a prediction). Unlike a ``SourceHandle`` (which
    takes fixed ``layer``/``location``/``where`` knobs), a capability's arguments
    are its *own* input schema — the training-time feature columns — so the
    handle passes keyword arguments straight through. ``help(handle)`` documents
    those fields.
    """

    def __init__(
        self,
        invoker: SDKToolInvoker,
        *,
        slug: str,
        qualified_name: str,
        title: str,
        description: str,
        input_schema: dict[str, Any],
        server_note: str | None = None,
    ) -> None:
        self._invoker = invoker
        # Set when the capability's server is not answering; it stays listed.
        self._server_note = server_note
        self._slug = slug
        self._qualified_name = qualified_name
        self._title = title
        self._one_liner = _first_line(description)
        self._input_schema = input_schema or {}
        # The capability's own vocabulary, for forgiving name resolution (shared
        # with data.sources; no hardcoded name map) — a first guess like
        # "weather" lands on the capability whose description says "weather".
        self._match_tokens = build_match_tokens(slug, title, description)
        self.__doc__ = self._build_doc()

    def _fields(self) -> list[str]:
        """The capability's input field names, in declared order."""
        props = self._input_schema.get("properties") or {}
        return list(props)

    def _build_doc(self) -> str:
        lines = [self._one_liner or f"ML capability '{self._slug}'.", ""]
        if self._server_note:
            lines.insert(0, f"[{self._server_note}] calls will fail until it recovers.")
        fields = self._fields()
        if fields:
            lines.append(
                f"Invoke: capabilities.{self._slug}({', '.join(f'{f}=...' for f in fields)})"
            )
            props = self._input_schema.get("properties") or {}
            required = set(self._input_schema.get("required") or [])
            lines.append("Fields:")
            for name in fields:
                prop = props.get(name) or {}
                ptype = prop.get("type", "any")
                desc = prop.get("description")
                req = "" if name in required else " (optional)"
                suffix = f" — {desc}" if desc else ""
                lines.append(f"  {name}: {ptype}{req}{suffix}")
        else:
            lines.append(f"Invoke: capabilities.{self._slug}(**fields)")
        lines.append("")
        lines.append("Returns the capability's result (e.g. a prediction).")
        return "\n".join(lines)

    def __call__(self, **fields: Any) -> dict[str, Any]:
        """Invoke this capability with its input fields.

        Pass the capability's own fields as keyword arguments — discover them
        with ``help(capabilities.<name>)``. They are forwarded to the deployed
        model unchanged.
        """
        return self._invoker.invoke(self._qualified_name, fields)

    def __repr__(self) -> str:
        one = f" — {self._one_liner}" if self._one_liner else ""
        flag = f"[{self._server_note}] " if self._server_note else ""
        return f"<capability {flag}{self._slug}{one}>"


class CapabilitiesNamespace(ResolvingNamespace):
    """``capabilities`` — registered ML capabilities as live, introspectable objects.

    Discover with ``dir(capabilities)`` (every capability name) and
    ``help(capabilities.<name>)`` (its input fields); invoke with
    ``capabilities.<name>(field=value, …)``. The set is enumerated on first use
    and cached; ``dir`` lists afresh, and a name the cache lacks is looked up
    once more against a fresh list. Unknown names self-heal by matching against each
    capability's own description (see :class:`ResolvingNamespace`), so a first
    guess resolves rather than dead-ends — the agent never invents a tool name.
    """

    _noun = "capability"
    _tool_group = _CAPABILITY_TOOL_GROUP
    # A build can register a capability while a turn is running.
    _reload_on_miss = True
    # ``_v<N>`` is the identity of a breaking-change fork, not registry noise.
    _strip_trailing_version = False

    def _enumerate(self) -> list[ToolSearchResult]:
        return self._invoker.list_capabilities()

    def _make_handle(
        self, slug: str, tool: Any, server_note: str | None = None
    ) -> CapabilityHandle:
        return CapabilityHandle(
            self._invoker,
            slug=slug,
            qualified_name=tool.qualified_name,
            title=tool.title or tool.name,
            description=tool.description,
            input_schema=tool.input_schema,
            server_note=server_note,
        )

    def _availability_hint(self, handles: dict[str, Any]) -> str:
        if handles:
            return (
                f" {len(handles)} capabilities available — list them with "
                "dir(capabilities), then invoke with capabilities.<name>(...)."
            )
        return (
            " No capabilities are registered this session. A capability is built "
            "with the automl skill."
        )

    def __repr__(self) -> str:
        handles = self._ensure_loaded()
        n = len(handles)
        if n == 0:
            return "<capabilities: none registered this session>"
        preview = ", ".join(sorted(handles)[:12])
        more = f", … (+{n - 12} more)" if n > 12 else ""
        return (
            f"<capabilities: {n} available — {preview}{more}. "
            f"dir(capabilities) lists all; capabilities.<name>(...) invokes>"
        )
